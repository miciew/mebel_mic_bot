import "server-only";
import { cache } from "react";
import { getCategories } from "@/lib/api/filters";

// Request-scoped memoization only; no new catalog cache or filtering rules.
export const navigationCategories = cache(() =>
  getCategories().catch(() => []),
);
