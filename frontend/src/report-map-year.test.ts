import { describe, expect, it } from "vitest";
import { latestMappedYear } from "./components/SummaryReport";

const WATER = ["intensity_1_km2", "intensity_2_km2", "intensity_3_km2", "intensity_4_km2"];

describe("annual report map year", () => {
  it("steps back from a latest year with no detected area", () => {
    const rows = [
      { year: 2022, intensity_0_km2: 9, intensity_2_km2: 0.4 },
      { year: 2024, intensity_0_km2: 10, intensity_1_km2: 0, intensity_4_km2: 0 },
      { year: 2023, intensity_0_km2: 9.5, intensity_1_km2: 0.2 },
    ];
    expect(latestMappedYear(rows, WATER)).toBe(2023);
    expect(latestMappedYear(rows.filter(row => row.year !== 2023), WATER)).toBe(2022);
  });

  it("uses the latest year when it has area, and when no year has any", () => {
    expect(latestMappedYear([{ year: 2023, intensity_1_km2: 1 }, { year: 2024, intensity_3_km2: 0.1 }], WATER)).toBe(2024);
    expect(latestMappedYear([{ year: 2023, intensity_0_km2: 5 }, { year: 2024, no_data_km2: 5 }], WATER)).toBe(2024);
    expect(latestMappedYear([], WATER)).toBeUndefined();
  });
});

describe("report area text", () => {
  it("shifts to m² below half a square kilometre", async () => {
    const { areaText } = await import("./components/SummaryReport");
    expect(areaText(0)).toBe("0 km²");
    expect(areaText(0.03)).toBe("30,000 m²");
    expect(areaText(0.4321)).toBe("432,100 m²");
    expect(areaText(0.0000004)).toBe("<1 m²");
    expect(areaText(0.5)).toBe("0.5 km²");
    expect(areaText(12.345)).toBe("12.35 km²");
    expect(areaText(0.2, 2, true)).toBe("+200,000 m²");
    expect(areaText(-0.2, 2, true)).toBe("-200,000 m²");
    expect(areaText(null)).toBe("Not available");
  });
});

describe("report chart area unit", () => {
  it("uses m² for a whole axis only when its largest value is below 0.5 km²", async () => {
    const { areaScale } = await import("./components/SummaryReport");
    expect(areaScale([0.01, 0.3, null])).toEqual({ unit: "m²", factor: 1_000_000 });
    expect(areaScale([0.01, 0.6])).toEqual({ unit: "km²", factor: 1 });
    expect(areaScale([0, 0])).toEqual({ unit: "km²", factor: 1 });
    expect(areaScale([-0.2, 0.1])).toEqual({ unit: "m²", factor: 1_000_000 });
  });
});
