import { describe, expect, it } from "vitest";
import {
  buildCatalogQuery,
  parseCatalogSearchParams,
} from "@/features/catalog/query";
describe("Catalog query", () => {
  it("round-trips all named dimensions without interpreting a text request", () => {
    const filters = {
      category: "Шкаф",
      min_width_cm: 120,
      max_width_cm: 180,
      max_height_cm: 240,
      min_depth_cm: 40,
      hit: true,
    };
    const query = buildCatalogQuery(filters);
    expect(parseCatalogSearchParams(new URLSearchParams(query))).toEqual(
      filters,
    );
    expect(query).not.toContain("cursor");
  });
  it("keeps exact dimensions as equal boundaries and allows zero price", () => {
    expect(
      parseCatalogSearchParams(
        new URLSearchParams("min_width_cm=180&max_width_cm=180&min_price=0"),
      ),
    ).toEqual({ min_width_cm: 180, max_width_cm: 180, min_price: 0 });
  });
  it("rejects invalid numeric URL filters instead of silently relaxing them", () => {
    for (const query of [
      "max_width_cm=NaN",
      "min_height_cm=-1",
      "width_cm=0",
      "min_width_cm=200&max_width_cm=100",
      "hit=maybe",
      "sort=unknown",
    ]) {
      expect(() =>
        parseCatalogSearchParams(new URLSearchParams(query)),
      ).toThrow();
    }
  });
});
