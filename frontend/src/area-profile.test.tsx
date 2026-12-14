import { cloneElement, useState, type ReactElement } from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("recharts", async importOriginal => {
  const recharts = await importOriginal<typeof import("recharts")>();
  return {
    ...recharts,
    ResponsiveContainer: ({ children }: { children: ReactElement<{ width: number; height: number }> }) =>
      cloneElement(children, { width: 600, height: 260 }),
  };
});

import AreaProfilePanel from "./components/AreaProfilePanel";

const classes = [
  ["Water", "#1a5bab"], ["Trees", "#358221"], ["Flooded Vegetation", "#87d19e"],
  ["Crops", "#ffdb5c"], ["Built Area", "#ed022a"], ["Bare Ground", "#ede9e4"],
  ["Snow/Ice", "#f2faff"], ["Clouds", "#c8c8c8"], ["Rangeland", "#c6ad8d"],
].map(([name, color], index) => ({ code: index + 1, name, color }));

const result = {
  aoi: { area_km2: 10 },
  classes,
  years: [2020, 2021],
  transition_years: [2020, 2021],
  annual: [2020, 2021].map(year => ({
    year, total_area_km2: 10, mapped_area_km2: 9, unclassified_area_km2: 1,
    classes: classes.map(item => ({
      ...item, area_km2: item.code === 1 ? 5 : 0.5,
      share_of_aoi_percent: item.code === 1 ? 50 : 5,
    })),
  })),
  comparison: classes.map(item => ({
    ...item, area_start_km2: 1, area_end_km2: 2, area_change_km2: 1,
  })),
  transitions: {
    flows: [
      { source: 1, target: 1, area_km2: 1 },
      { source: 1, target: 2, area_km2: 2 },
      { source: 2, target: 1, area_km2: 3 },
    ],
  },
};

function TestAreaProfile() {
  const [selectedClass, setSelectedClass] = useState<number | null>(null);
  return <AreaProfilePanel result={result} year={2021}
    selectedClass={selectedClass} onSelectClass={setSelectedClass} />;
}

describe("Area Profile linked transitions", () => {
  it("shows each major aquifer with its principal color shade", () => {
    const profile = { principal_aquifers: [{ name: "Alluvium", color: "#2563eb", area_sq_km: 8,
      major_aquifers: [
        { name: "Older", shade: "#7fa7ef", area_sq_km: 5, percentage_of_aoi: 50 },
        { name: "Younger", shade: "#1949ae", area_sq_km: 3, percentage_of_aoi: 30 },
      ] }], unmapped_area_sq_km: 2, unmapped: { color: "#eeeeee", percentage_of_aoi: 20 } };
    const view = render(<AreaProfilePanel result={{ ...result, aquifer_profile: profile }} year={2021}
      selectedClass={null} onSelectClass={() => {}} />);
    fireEvent.click(screen.getByRole("tab", { name: "Aquifer" }));
    expect(screen.getByText("Major aquifer breakdown")).toBeTruthy();
    const older = screen.getByText("Alluvium — Older · 50.00%");
    expect(older.querySelector("i")?.getAttribute("style")).toContain("rgb(127, 167, 239)");
    expect(screen.getByText("Alluvium — Younger · 30.00%")).toBeTruthy();
    expect(screen.getByText("Unmapped Area · 20.00%")).toBeTruthy();
    view.unmount();
  });

  it("switches between Site Profile sub-panels while retaining land-cover selection", () => {
    const view = render(<TestAreaProfile />);
    const landCover = screen.getByRole("tab", { name: "Land Cover" });
    const soil = screen.getByRole("tab", { name: "Soil Profile" });
    expect(landCover.getAttribute("aria-selected")).toBe("true");
    const panel = screen.getByRole("tabpanel", { name: "Land Cover" });
    expect(panel.id).toBe(landCover.getAttribute("aria-controls"));
    fireEvent.click(screen.getByRole("button", { name: /Water to Trees/ }));
    fireEvent.mouseEnter(screen.getByRole("button", { name: /From Water/ }));
    expect(screen.getByRole("tooltip")).toBeTruthy();

    fireEvent.click(soil);
    expect(soil.getAttribute("aria-selected")).toBe("true");
    expect(screen.getByText("Soil and aquifer data are unavailable. Run the analysis again to create the soil profile.")).toBeTruthy();
    expect(screen.getByText("Administrative Profile")).toBeTruthy();
    expect(screen.queryByRole("tooltip")).toBeNull();
    expect(screen.queryByRole("button", { name: /Water to Trees/ })).toBeNull();

    const aquifer = screen.getByRole("tab", { name: "Aquifer" });
    fireEvent.click(aquifer);
    expect(screen.getByText("Aquifer data is unavailable. Run the analysis again to create the aquifer profile.")).toBeTruthy();
    fireEvent.keyDown(window, { key: "Escape" });
    fireEvent.click(landCover);
    expect(screen.getByRole("button", { name: /Water to Trees/ }).getAttribute("fill-opacity")).toBe("0.62");
    expect(screen.getByRole("button", { name: /Trees to Water/ }).getAttribute("fill-opacity")).toBe("0.08");
    view.unmount();
  });

  it("shows intersecting administrative areas first and hides classes absent in every year", () => {
    const filtered = {
      ...result,
      administrative_areas: { village: ["Alpha", "Beta"], subdistrict: ["Sub"], district: ["District"], state: ["State"] },
      annual: result.annual.map(row => ({ ...row, classes: row.classes.map(item =>
        item.code === 3 ? { ...item, area_km2: 0, share_of_aoi_percent: 0 } : item) })),
    };
    const view = render(<AreaProfilePanel result={filtered} year={2021}
      selectedClass={null} onSelectClass={() => {}} />);
    expect(view.container.querySelector(".area-profile-results > :first-child")?.textContent).toContain("Alpha, Beta");
    expect(screen.getByText("Sub-district")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Flooded Vegetation/ })).toBeNull();
    view.unmount();
  });

  it("explains that transitions need multiple years", () => {
    const singleYear = { ...result, years: [2020], annual: [result.annual[0]] };
    const view = render(<AreaProfilePanel result={singleYear} year={2020}
      selectedClass={null} onSelectClass={() => {}} />);
    expect(screen.getByText("Transitions require at least two available years.")).toBeTruthy();
    expect(view.container.querySelectorAll(".lulc-change-kpi")[0].textContent).toContain("—Requires at least two years");
    expect(view.container.querySelectorAll(".lulc-change-kpi")[1].textContent).toContain("—Requires at least two years");
    view.unmount();
  });

  it("shows the largest net gain and loss among classified classes", () => {
    const changed = { ...result, comparison: [
      { code: 1, name: "Water", area_change_km2: 2 },
      { code: 4, name: "Crops", area_change_km2: -10.07 },
      { code: 5, name: "Built Area", area_change_km2: 4.26 },
      { code: 2, name: "Trees", area_change_km2: -1 },
      { code: 255, name: "Unclassified / No data", area_change_km2: 100 },
    ] };
    const view = render(<AreaProfilePanel result={changed} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    const cards = view.container.querySelectorAll(".lulc-kpis .kpi");
    expect(cards).toHaveLength(6);
    expect(cards[0].textContent).toContain("Prominent land cover");
    expect(cards[1].textContent).toBe("Largest net gain+4.26 km²Built Area · 2020–2021");
    expect(cards[2].textContent).toBe("Largest net loss-10.07 km²Crops · 2020–2021");
    expect(cards[3].textContent).toContain("Prominent soil type");
    expect(cards[4].textContent).toContain("Prominent soil texture");
    expect(cards[5].textContent).toContain("Prominent aquifer");
    view.rerender(<AreaProfilePanel result={{ ...changed, comparison: [
      { code: 1, name: "Water", area_change_km2: 0 },
      { code: 255, name: "Unclassified / No data", area_change_km2: -100 },
    ] }} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    expect(cards[1].textContent).toBe("Largest net gain—No net gain");
    expect(cards[2].textContent).toBe("Largest net loss—No net loss");
    view.unmount();
  });

  it("shows soil type and existing interpretations in dismissible floating boxes", () => {
    const data = { ...result,
      soil_type_profile: { categories: [
        { name: "Mixed Red and Black Soils", color: "#8f4850", area_sq_km: 6, percentage_of_aoi: 60 },
        { name: "Red and Yellow Soils", color: "#d18449", area_sq_km: 2, percentage_of_aoi: 20 },
      ], ambiguous_overlap: { area_sq_km: 1, percentage_of_aoi: 10, color: "#a855f7" },
      unmapped: { area_sq_km: 1, percentage_of_aoi: 10, color: "#f3f4f6" } },
      soil_profile: { categories: [
        { source_value: 0, name: "Data Not Available", area_sq_km: 9, percentage_of_aoi: 90 },
        { source_value: 1, name: "Fine Texture", area_sq_km: 4, percentage_of_aoi: 40, interpretation: "Clay-rich soil." },
      ] },
      aquifer_profile: { principal_aquifers: [
        { name: "Alluvium", area_sq_km: 7, percentage_of_aoi: 70, interpretation: "Porous aquifer." },
      ] },
    };
    const view = render(<AreaProfilePanel result={data} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    const cards = view.container.querySelectorAll(".lulc-kpis .kpi");
    expect(cards[3].textContent).toContain("Mixed Red and Black Soils");
    expect(cards[4].textContent).toContain("Fine Texture");
    for (const [label, expected] of [
      ["prominent land cover", "Interpretation will be added."],
      ["prominent soil type", "Interpretation will be added."],
      ["prominent soil texture", "Clay-rich soil."],
      ["prominent aquifer", "Porous aquifer."],
    ]) {
      fireEvent.click(screen.getByRole("button", { name: new RegExp(`Show interpretation for ${label}`, "i") }));
      expect(screen.getByRole("dialog").textContent).toContain(expected);
    }
    fireEvent.scroll(window);
    expect(screen.getByRole("dialog").textContent).toContain("Porous aquifer.");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: /Show interpretation for prominent aquifer/i }).getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(screen.getByRole("button", { name: /Show interpretation for prominent soil texture/i }));
    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "Soil Profile" }));
    const headings = [...screen.getByRole("tabpanel", { name: "Soil Profile" }).querySelectorAll("h4")];
    expect(headings.map(heading => heading.textContent)).toEqual(["Soil type breakdown", "Soil texture breakdown"]);
    expect(screen.getByText("Mixed Red and Black Soils · 60.00%")).toBeTruthy();
    expect(screen.getByText("Red and Yellow Soils · 20.00%")).toBeTruthy();
    expect(screen.getByText("Ambiguous Overlap · 10.00%")).toBeTruthy();
    expect(screen.getByText("Unmapped Area · 10.00%")).toBeTruthy();
    view.unmount();
  });

  it("shows the largest classified class for the selected year and its change from the baseline", () => {
    const annual = result.annual.map(row => ({ ...row, classes: [
      ...row.classes.map(item => ({ ...item,
        area_km2: item.code === 1 ? (row.year === 2020 ? 6 : 1) : item.code === 2 ? (row.year === 2020 ? 2 : 7) : 0,
        share_of_aoi_percent: item.code === 1 ? (row.year === 2020 ? 60 : 10) : item.code === 2 ? (row.year === 2020 ? 20 : 70) : 0,
      })),
      { code: 255, name: "Unclassified / No data", color: "#aaa", area_km2: 100, share_of_aoi_percent: 100 },
    ] }));
    const view = render(<AreaProfilePanel result={{ ...result, annual }} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    const cards = view.container.querySelectorAll(".profile-summary-primary .kpi");
    expect(cards[0].textContent).toContain("Prominent land cover");
    expect(cards[0].textContent).toContain("Trees");
    view.rerender(<AreaProfilePanel result={{ ...result, annual }} year={2020} selectedClass={null} onSelectClass={() => {}} />);
    expect(cards[0].textContent).toContain("Water");

    const declining = annual.map(row => ({ ...row, classes: row.classes.map(item =>
      item.code === 2 && row.year === 2020 ? { ...item, area_km2: 8 } : item) }));
    view.rerender(<AreaProfilePanel result={{ ...result, annual: declining }} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    expect(view.container.querySelector(".profile-summary-primary .kpi")?.textContent).toContain("Trees");

    const missingBaseline = annual.map(row => ({ ...row, classes: row.year === 2020
      ? row.classes.filter(item => item.code !== 2) : row.classes }));
    view.rerender(<AreaProfilePanel result={{ ...result, annual: missingBaseline }} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    expect(view.container.querySelector(".profile-summary-primary .kpi")?.textContent).toContain("Trees");

    const unclassified = annual.map(row => ({ ...row, classes: row.classes.map(item =>
      item.code === 255 ? item : { ...item, area_km2: 0 }) }));
    view.rerender(<AreaProfilePanel result={{ ...result, annual: unclassified, transitions: { flows: [] } }}
      year={2021} selectedClass={null} onSelectClass={() => {}} />);
    expect(view.container.querySelector(".profile-summary-primary .kpi")?.textContent).toContain("—");
    view.unmount();
  });

  it("uses fixed percentage ticks and labelled axes without a separate map year selector", () => {
    const rounded = { ...result, annual: result.annual.map(row => ({ ...row,
      classes: row.classes.map(item => item.code === 1 ? { ...item, share_of_aoi_percent: 50.000000000003 } : item),
    })) };
    const view = render(<AreaProfilePanel result={rounded} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    expect(screen.getByText("Year")).toBeTruthy();
    expect(screen.getByText("AOI area (%)")).toBeTruthy();
    expect(screen.getByText("100%")).toBeTruthy();
    expect(screen.queryByLabelText("Map year")).toBeNull();
    expect(view.container.querySelector(".recharts-yAxis")?.textContent).not.toMatch(/0000003/);
    view.unmount();
  });

  it("selects outgoing, incoming, and individual flows, and clears repeated selections", () => {
    const view = render(<TestAreaProfile />);
    const outgoing = screen.getByRole("button", { name: /Water to Trees/ });
    const incoming = screen.getByRole("button", { name: /Trees to Water/ });

    fireEvent.click(screen.getByRole("button", { name: /From Water/ }));
    expect(outgoing.getAttribute("fill-opacity")).toBe("0.62");
    expect(incoming.getAttribute("fill-opacity")).toBe("0.08");

    fireEvent.click(screen.getByRole("button", { name: /To Water/ }));
    expect(outgoing.getAttribute("fill-opacity")).toBe("0.08");
    expect(incoming.getAttribute("fill-opacity")).toBe("0.62");

    fireEvent.click(outgoing);
    expect(outgoing.getAttribute("fill-opacity")).toBe("0.62");
    expect(incoming.getAttribute("fill-opacity")).toBe("0.08");
    fireEvent.click(outgoing);
    expect(outgoing.getAttribute("fill-opacity")).toBe("0.62");
    expect(incoming.getAttribute("fill-opacity")).toBe("0.62");

    fireEvent.keyDown(document, { key: "Escape" });
    expect(outgoing.getAttribute("fill-opacity")).toBe("0.62");
    expect(incoming.getAttribute("fill-opacity")).toBe("0.62");
    view.unmount();
  });

  it("expands charts without losing Sankey selection and closes by button, backdrop, or Escape", () => {
    const view = render(<TestAreaProfile />);
    const outgoing = screen.getByRole("button", { name: /Water to Trees/ });
    const incoming = screen.getByRole("button", { name: /Trees to Water/ });
    fireEvent.click(screen.getByRole("button", { name: /From Water/ }));
    fireEvent.click(screen.getByRole("button", { name: /Maximize Land Cover Transitions/ }));
    let dialog = screen.getByRole("dialog", { name: /Land Cover Transitions/ });
    expect(within(dialog).getByRole("button", { name: /Water to Trees/ })).toBe(outgoing);
    expect(incoming.getAttribute("fill-opacity")).toBe("0.08");
    const close = within(dialog).getByRole("button", { name: /Close Land Cover Transitions/ });
    expect(document.activeElement).toBe(close);
    fireEvent.keyDown(close, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(incoming.getAttribute("fill-opacity")).toBe("0.08");
    fireEvent.click(screen.getByRole("button", { name: /Maximize Land Cover Transitions/ }));
    fireEvent.click(document.querySelector(".chart-window-backdrop")!);
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Maximize Annual land-cover composition/ }));
    dialog = screen.getByRole("dialog", { name: "Annual land-cover composition" });
    fireEvent.click(within(dialog).getByRole("button", { name: /Close Annual land-cover composition/ }));
    expect(screen.queryByRole("dialog")).toBeNull();
    view.unmount();
  });

  it("scales node bars and ribbon endpoints by the same area, including tiny and zero flows", () => {
    const proportional = { ...result, transitions: { ...result.transitions, flows: [
      { source: 1, target: 1, area_km2: 2 },
      { source: 1, target: 2, area_km2: 4 },
      { source: 2, target: 1, area_km2: 2 },
      { source: 255, target: 2, area_km2: 0.00001 },
    ] } };
    const view = render(<AreaProfilePanel result={proportional} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    const node = (label: string) => screen.getByRole("button", { name: new RegExp(label) });
    const height = (element: HTMLElement) => parseFloat(element.querySelector("i")!.style.height);
    const top = (element: HTMLElement) => parseFloat(element.style.top)
      + (parseFloat(element.style.height) - height(element)) / 2;
    const fromWater = node("From Water"), fromTrees = node("From Trees");
    const toWater = node("To Water"), toTrees = node("To Trees");
    expect(height(fromWater) / height(fromTrees)).toBeCloseTo(3);
    expect(height(toWater) / height(toTrees)).toBeCloseTo(4 / 4.00001);
    expect(height(node("From Unclassified"))).toBeGreaterThan(0);
    expect(height(node("To Unclassified"))).toBe(0);
    expect(height(node("From Crops"))).toBe(0);
    const first = screen.getByRole("button", { name: /Water to Water/ }).getAttribute("d")!;
    const second = screen.getByRole("button", { name: /Water to Trees/ }).getAttribute("d")!;
    const endpoints = (path: string) => {
      const match = path.match(/^M 0 ([\d.]+) C 130 [\d.]+, 270 [\d.]+, 400 ([\d.]+) L 400 ([\d.]+)/)!;
      return match.slice(1).map(Number);
    };
    const [sourceStart, targetStart, targetEnd] = endpoints(first);
    const [nextSourceStart, nextTargetStart, nextTargetEnd] = endpoints(second);
    expect(sourceStart).toBeCloseTo(top(fromWater));
    expect(targetStart).toBeCloseTo(top(toWater));
    expect(targetEnd - targetStart).toBeCloseTo(height(fromTrees));
    expect(nextSourceStart).toBeCloseTo(sourceStart + targetEnd - targetStart);
    expect(nextTargetStart).toBeCloseTo(top(toTrees));
    expect(nextTargetEnd - nextTargetStart).toBeCloseTo(height(fromWater) - height(fromTrees));
    view.unmount();
  });

  it("shows endpoint class details on hover or focus without treating missing data as a conversion", () => {
    const detailed = { ...result,
      annual: result.annual.map((row, index) => ({ ...row, classes: row.classes.map(item =>
        item.code === 1 && index === 1 ? { ...item, area_km2: 7, share_of_aoi_percent: 70 } : item) })),
      transitions: { ...result.transitions, flows: [...result.transitions.flows,
        { source: 255, target: 1, area_km2: 9 }, { source: 1, target: 255, area_km2: 8 }] },
    };
    const view = render(<AreaProfilePanel result={detailed} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    const fromWater = screen.getByRole("button", { name: /From Water/ });
    fireEvent.mouseEnter(fromWater);
    let tooltip = screen.getByRole("tooltip");
    expect(fromWater.getAttribute("aria-describedby")).toBe(tooltip.id);
    expect(within(tooltip).getByText("2020").closest("tr")?.textContent).toContain("5.0050.00%");
    expect(within(tooltip).getByText("2021").closest("tr")?.textContent).toContain("7.0070.00%");
    expect(tooltip.textContent).toContain("+2.00 km²");
    expect(tooltip.textContent).toContain("+20.00 pp");
    expect(tooltip.textContent).toContain("+3.00 km² | 30.00% | Trees → Water");
    expect(tooltip.textContent).toContain("−2.00 km² | 20.00% | Water → Trees");
    expect(tooltip.textContent).toContain("major transitions exclude no-data flows");
    fireEvent.mouseLeave(fromWater);
    expect(screen.queryByRole("tooltip")).toBeNull();
    const missing = screen.getByRole("button", { name: /From Unclassified/ });
    fireEvent.focus(missing);
    tooltip = screen.getByRole("tooltip");
    expect(tooltip.textContent).toContain("not a confirmed land-cover change");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.focus(screen.getByRole("button", { name: "Water" }));
    expect(screen.getByRole("tooltip").textContent).toContain("Major transitions");
    fireEvent.blur(screen.getByRole("button", { name: "Water" }));
    expect(screen.queryByRole("tooltip")).toBeNull();
    view.unmount();
  });

  it("handles a profile with no flows and dismisses details on scroll", () => {
    const empty = { ...result, transitions: { ...result.transitions, flows: [] } };
    const view = render(<AreaProfilePanel result={empty} year={2021} selectedClass={null} onSelectClass={() => {}} />);
    const water = screen.getByRole("button", { name: /From Water/ });
    expect(water.querySelector("i")!.style.height).toBe("0px");
    fireEvent.mouseEnter(water);
    expect(screen.getByRole("tooltip").textContent).toContain("No mapped class-to-class transition identified.");
    fireEvent.scroll(window);
    expect(screen.queryByRole("tooltip")).toBeNull();
    view.unmount();
  });

  it("shows one-sided flows separately from confirmed changes and links no-data selection", () => {
    const expanded = { ...result, transitions: {
      flow_class_codes: [...classes.map(item => item.code), 255],
      one_sided_area_km2: 12,
      flows: [
        { source: 1, target: 2, area_km2: 2 },
        { source: 255, target: 2, area_km2: 5 },
        { source: 1, target: 255, area_km2: 7 },
      ],
    } };
    function Panel() {
      const [selection, setSelection] = useState<number | null>(null);
      return <><AreaProfilePanel result={expanded} year={2021} selectedClass={selection} onSelectClass={setSelection} />
        <div data-testid="selection">{selection ?? "none"}</div></>;
    }
    const view = render(<Panel />);
    const fromMissing = screen.getByRole("button", { name: /Unclassified \/ No data to Trees/ });
    const toMissing = screen.getByRole("button", { name: /Water to Unclassified \/ No data/ });
    expect(screen.getByText(/2.00 km² changed class where both years are classified/).textContent)
      .toContain("12.0 km² is classified in only one year");
    const svg = view.container.querySelector(".lulc-sankey svg")!;
    expect(Number(svg.getAttribute("viewBox")!.split(" ")[3])).toBeGreaterThan(439);
    fireEvent.click(screen.getByRole("button", { name: /From Unclassified \/ No data/ }));
    expect(screen.getByTestId("selection").textContent).toBe("255");
    expect(fromMissing.getAttribute("fill-opacity")).toBe("0.62");
    expect(toMissing.getAttribute("fill-opacity")).toBe("0.08");
    fireEvent.click(toMissing);
    expect(screen.getByTestId("selection").textContent).toBe("1");
    expect(toMissing.getAttribute("fill-opacity")).toBe("0.62");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByTestId("selection").textContent).toBe("none");
    view.unmount();
  });
});
