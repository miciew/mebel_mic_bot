"use client";
import Link from "next/link";
import { useFavorites } from "@/features/favorites/useFavorites";
import { Icon } from "@/components/ui/Icon";
export function FavoritesLink() {
  const { ids, ready } = useFavorites();
  return (
    <Link
      href="/favorites"
      className="favorites-link"
      aria-label={`Избранное: ${ready ? ids.length : 0}`}
    >
      <Icon name="heart" />
      <span>Избранное</span>
      <span className="favorites-count">{ready ? ids.length : 0}</span>
    </Link>
  );
}
