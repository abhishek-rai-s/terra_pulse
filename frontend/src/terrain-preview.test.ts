import { describe, expect, it, vi } from "vitest";
import { terrainPreview } from "./api";

describe("terrain previews", () => {
  it("does not reuse a cached class map after reclassification", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true, blob: async () => new Blob(),
      headers: new Headers({ "X-Bounds": "[[0,0],[1,1]]", "X-Legend": "{}" }),
    }));
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:test") });
    try {
      await terrainPreview("result", "twi_class");
      expect(fetchMock).toHaveBeenCalledWith("/api/terrain/analyses/result/preview?layer=twi_class", { cache: "no-store" });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
