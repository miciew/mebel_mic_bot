"use client";
import { useFavorites } from "./useFavorites";
import { Icon } from "@/components/ui/Icon";

export function FavoriteButton({
  id,
  name,
  large = false,
}: {
  id: string;
  name: string;
  large?: boolean;
}) {
  const { ids, ready, toggle } = useFavorites();
  const selected = ids.includes(id);
  return (
    <button
      type="button"
      className={`favorite-button ${selected ? "is-favorite" : ""} ${large ? "favorite-large" : ""}`}
      aria-label={`${selected ? "Убрать из избранного" : "Добавить в избранное"}: ${name || id}`}
      aria-pressed={selected}
      disabled={!ready}
      onClick={(event) => {
        event.stopPropagation();
        toggle(id);
      }}
    >
      <Icon name="heart" fill={selected ? "currentColor" : "none"} />
      {large && <span>{selected ? "В избранном" : "В избранное"}</span>}
    </button>
  );
}
