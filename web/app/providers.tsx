"use client";
import type { ReactNode } from "react";
import { FavoritesProvider } from "@/features/favorites/FavoritesProvider";
import { SearchProvider } from "@/features/search/SearchProvider";
export function Providers({ children }: { children: ReactNode }) {
  return (
    <FavoritesProvider>
      <SearchProvider>{children}</SearchProvider>
    </FavoritesProvider>
  );
}
