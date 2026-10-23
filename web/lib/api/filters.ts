import type { CatalogFilters, FilterOptions, FilterValue } from "@/types/api";
import { buildCatalogQuery } from "@/features/catalog/query";
import { apiRequest } from "./client";

export function getFilters(filters: CatalogFilters = {}, signal?: AbortSignal) {
  const query = new URLSearchParams(buildCatalogQuery(filters));
  query.delete("sort");
  query.delete("limit");
  return apiRequest<FilterOptions>(`/api/filters?${query}`, { signal });
}
export function getCategories(signal?: AbortSignal) {
  return apiRequest<FilterValue[]>("/api/categories", { signal });
}
