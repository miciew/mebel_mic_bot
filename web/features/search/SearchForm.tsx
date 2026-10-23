"use client";
import { useRouter } from "next/navigation";
import { useId, useState, type FormEvent } from "react";
import { Icon } from "@/components/ui/Icon";
import { PhotoUpload } from "./PhotoUpload";
import { usePhotoState } from "./SearchProvider";

export function SearchForm({
  initialQuery = "",
  photoMode = false,
  onSearch,
  label = "Поиск мебели",
  variant = "default",
}: {
  initialQuery?: string;
  photoMode?: boolean;
  onSearch?: (q: string) => void;
  label?: string;
  variant?: "default" | "inline" | "nav";
}) {
  const router = useRouter();
  const inputId = useId();
  const { photo, caption, submitPhoto } = usePhotoState();
  const [withPhoto, setWithPhoto] = useState(photoMode);
  const [query, setQuery] = useState(
    initialQuery || (photoMode ? caption : ""),
  );
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (withPhoto) {
      if (!photo) return;
      submitPhoto(query.trim());
      router.push("/catalog?mode=photo");
    } else if (query.trim()) {
      if (onSearch) onSearch(query.trim());
      else router.push(`/catalog?${new URLSearchParams({ q: query.trim() })}`);
    }
  }
  const photoButton = (
    <button
      type="button"
      className="text-button photo-toggle"
      aria-pressed={withPhoto}
      onClick={() => setWithPhoto((value) => !value)}
    >
      <Icon name={withPhoto ? "search" : "camera"} />
      {withPhoto ? "Поиск текстом" : "Найти по фото"}
    </button>
  );
  return (
    <form
      className={`search-form search-${variant} ${withPhoto ? "with-photo" : ""}`}
      onSubmit={submit}
      role="search"
      aria-label={label}
    >
      {variant === "default" && (
        <div className="search-mode">
          <span>
            {withPhoto
              ? "Найдём похожую мебель"
              : "Модель, артикул или описание"}
          </span>
          {photoButton}
        </div>
      )}
      {withPhoto && <PhotoUpload />}
      <label className="sr-only" htmlFor={inputId}>
        {withPhoto ? "Что уточнить к фотографии?" : "Что вы ищете?"}
      </label>
      <div className="search-controls">
        <div className="search-input-row">
          <span className="search-icon">
            <Icon name="search" />
          </span>
          <input
            id={inputId}
            type="search"
            value={query}
            maxLength={1000}
            required={!withPhoto}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={
              variant === "nav"
                ? "Поиск мебели…"
                : withPhoto
                  ? "Например, белая кухня до 150000"
                  : "Белая кухня до 150 000 ₽"
            }
          />
          <button
            className="button"
            type="submit"
            disabled={withPhoto && !photo}
            aria-label={variant === "nav" ? "Найти в каталоге" : undefined}
          >
            {variant === "nav" ? (
              <Icon name="search" />
            ) : (
              <>
                {withPhoto ? "Найти похожее" : "Найти"}
                <Icon name="arrow" />
              </>
            )}
          </button>
        </div>
        {variant === "inline" && photoButton}
      </div>
      {variant === "default" && (
        <p className="search-hint">
          {withPhoto
            ? "Можно добавить цвет, модель, бюджет или размеры. Все условия будут учтены вместе."
            : "Например: Анна · MIC00265 · диван дельфин до 80000"}
        </p>
      )}
    </form>
  );
}
