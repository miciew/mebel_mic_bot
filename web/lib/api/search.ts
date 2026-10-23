import type { Interpretation, SearchResponse } from "@/types/api";
import { apiRequest } from "./client";

export function searchProducts(
  q: string,
  signal?: AbortSignal,
  interpretation?: Interpretation,
  categoryChoice?: string,
) {
  const params = new URLSearchParams({ q });
  if (interpretation) params.set("interpretation", interpretation);
  if (categoryChoice) params.set("category_choice", categoryChoice);
  return apiRequest<SearchResponse>(`/api/search?${params}`, { signal });
}
