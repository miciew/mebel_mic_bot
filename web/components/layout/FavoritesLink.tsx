"use client";
import Link from "next/link";
import { useFavorites } from "@/features/favorites/useFavorites";
export function FavoritesLink() {
  const { ids, ready } = useFavorites();
  return (
    <Link
      href="/favorites"
      className="favorites-link"
      aria-label={`Избранное: ${ready ? ids.length : 0}`}
    >
      <span aria-hidden="true">♡</span>
      <span>Избранное</span>
      <span className="favorites-count">{ready ? ids.length : 0}</span>
    </Link>
  );
}
