import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", async importOriginal => ({ ...(await importOriginal<typeof import("./api")>()), downloadBundle: vi.fn(async () => new Blob(["zip"])) }));

import DownloadDialog from "./components/DownloadDialog";
import { downloadBundle } from "./api";

afterEach(cleanup);

describe("DownloadDialog", () => {
  it("offers shapefiles for vector datasets and groundwater downloads", async () => {
    vi.mocked(downloadBundle).mockClear();
    URL.createObjectURL = vi.fn(() => "blob:x"); URL.revokeObjectURL = vi.fn();
    render(<DownloadDialog onClose={vi.fn()} vegetation={null} water={null} areaProfile={{ id: "p1", status: "completed" }}
      groundwaterAvailable geometry={{ type: "Polygon", coordinates: [] }} startYear={2020} endYear={2021} onAnalysisUpdate={vi.fn()} />);
    expect(screen.getByRole("columnheader", { name: "Raster / Shapefile" })).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { name: "Soil texture Shapefile" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Aquifer Shapefile" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Groundwater CSV" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Groundwater Shapefile" }));
    fireEvent.click(screen.getByRole("button", { name: "Download ZIP" }));
    await waitFor(() => expect(downloadBundle).toHaveBeenCalled());
    const body = vi.mocked(downloadBundle).mock.calls[0][0] as { items: unknown };
    expect(body.items).toEqual({ soil: ["shapefile"], aquifer: ["shapefile"], groundwater: ["csv", "shapefile"] });
  });

  it("disables datasets that were not run and downloads only the selection", async () => {
    vi.mocked(downloadBundle).mockClear();
    URL.createObjectURL = vi.fn(() => "blob:x"); URL.revokeObjectURL = vi.fn();
    const onClose = vi.fn();
    render(<DownloadDialog onClose={onClose} vegetation={null} water={null} areaProfile={{ id: "p1", status: "completed" }}
      geometry={{ type: "Polygon", coordinates: [] }} startYear={2020} endYear={2021} onAnalysisUpdate={vi.fn()} />);
    expect((screen.getByRole("checkbox", { name: "Vegetation CSV" }) as HTMLInputElement).disabled).toBe(true);
    expect(screen.queryByRole("checkbox", { name: "Climatology raster" })).toBeNull();
    const download = screen.getByRole("button", { name: "Download ZIP" }) as HTMLButtonElement;
    expect(download.disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: "Soil texture CSV" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Land cover (LULC) raster" }));
    fireEvent.click(download);
    await waitFor(() => expect(downloadBundle).toHaveBeenCalled());
    const body = vi.mocked(downloadBundle).mock.calls[0][0] as any;
    expect(body.items).toEqual({ lulc: ["raster"], soil: ["csv"] });
    expect(body.analyses.area_profile).toBe("p1");
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });
});
