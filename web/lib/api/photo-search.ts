import type { Interpretation, SearchResponse } from "@/types/api";
import { apiRequest } from "./client";

export const MAX_PHOTO_BYTES = 10 * 1024 * 1024;
export function searchPhoto(
  image: File,
  q: string,
  signal?: AbortSignal,
  interpretation?: Interpretation,
  categoryChoice?: string,
) {
  const body = new FormData();
  body.set("image", image);
  if (q.trim()) body.set("q", q.trim());
  if (interpretation) body.set("interpretation", interpretation);
  if (categoryChoice) body.set("category_choice", categoryChoice);
  return apiRequest<SearchResponse>("/api/photo-search", {
    method: "POST",
    body,
    signal,
  });
}
