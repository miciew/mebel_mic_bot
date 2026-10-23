"use client";
import { useFavorites } from "./useFavorites";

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
      <span aria-hidden="true">{selected ? "♥" : "♡"}</span>
      {large && <span>{selected ? "В избранном" : "В избранное"}</span>}
    </button>
  );
}
