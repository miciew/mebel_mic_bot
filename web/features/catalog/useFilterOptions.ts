"use client";
import { useEffect, useState } from "react";
import type { CatalogFilters, FilterOptions } from "@/types/api";
import { getCategories, getFilters } from "@/lib/api/filters";
import { errorMessage, isAbort } from "@/lib/api/client";
import { buildCatalogQuery, parseCatalogSearchParams } from "./query";

export function useFilterOptions(filters: CatalogFilters) {
  const key = buildCatalogQuery(filters);
  const [options, setOptions] = useState<FilterOptions | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const params = parseCatalogSearchParams(new URLSearchParams(key));
    Promise.all([
      getFilters(params, controller.signal),
      getCategories(controller.signal),
    ])
      .then(([value, categories]) => {
        if (!controller.signal.aborted) {
          setOptions({ ...value, categories });
          setError("");
        }
      })
      .catch((error) => {
        if (!isAbort(error) && !controller.signal.aborted)
          setError(errorMessage(error));
      });
    return () => controller.abort();
  }, [key]);
  return { options, error };
}
