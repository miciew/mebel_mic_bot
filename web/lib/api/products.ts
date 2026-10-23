import type { CatalogParams, Product, ProductFeed } from "@/types/api";
import { buildCatalogQuery } from "@/features/catalog/query";
import { apiRequest } from "./client";

export function getProducts(
  filters: CatalogParams = {},
  cursor?: string | null,
  signal?: AbortSignal,
) {
  return apiRequest<ProductFeed>(
    `/api/products?${buildCatalogQuery(filters, cursor)}`,
    { signal },
  );
}
export function getProduct(id: string, signal?: AbortSignal) {
  return apiRequest<Product>(`/api/products/${encodeURIComponent(id)}`, {
    signal,
  });
}
