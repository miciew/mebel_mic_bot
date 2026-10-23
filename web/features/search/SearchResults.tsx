"use client";
import { useRouter } from "next/navigation";
import type { Interpretation } from "@/types/api";
import { ProductGrid } from "@/components/products/ProductGrid";
import { Skeletons } from "@/components/ui/Skeletons";
import { ErrorState } from "@/components/ui/ErrorState";
import { EmptyState } from "@/components/ui/EmptyState";
import { SearchForm } from "./SearchForm";
import { usePhotoState } from "./SearchProvider";
import { useUnifiedSearch } from "./useUnifiedSearch";
import { ClarificationPanel } from "./ClarificationPanel";
import { queryCaptions } from "@/features/catalog/query";

export function SearchResults({
  q,
  photoMode,
  interpretation,
  categoryChoice,
}: {
  q: string;
  photoMode: boolean;
  interpretation?: Interpretation;
  categoryChoice?: string;
}) {
  const router = useRouter();
  const { caption, submission, submitPhoto } = usePhotoState();
  const search = useUnifiedSearch(
    q,
    photoMode,
    submission,
    interpretation,
    categoryChoice,
  );
  function submit(value: string, choice?: Interpretation, category?: string) {
    const selected =
      choice ??
      (category
        ? photoMode
          ? submission?.interpretation
          : interpretation
        : undefined);
    if (photoMode) submitPhoto(value, selected, category);
    else {
      const params = new URLSearchParams({ q: value });
      if (selected) params.set("interpretation", selected);
      if (category) params.set("category_choice", category);
      if (
        value === q &&
        selected === interpretation &&
        category === categoryChoice
      )
        void search.retry();
      else router.push(`/catalog?${params}`);
    }
  }
  const result = search.result;
  return (
    <section className="search-workbench">
      <SearchForm
        key={`${photoMode}:${q}`}
        initialQuery={q}
        photoMode={photoMode}
        onSearch={(value) => {
          if (!photoMode && value === q && !interpretation && !categoryChoice)
            void search.retry();
          else router.push(`/catalog?${new URLSearchParams({ q: value })}`);
        }}
      />
      {search.loading && (
        <>
          <p className="search-progress" role="status">
            {photoMode
              ? "Ищем похожую мебель…"
              : "Подбираем подходящие товары…"}
          </p>
          <Skeletons />
        </>
      )}
      {search.error && (
        <ErrorState message={search.error} retry={search.retry} />
      )}
      {result && (
        <div className="active-filters" aria-label="Условия поиска">
          {queryCaptions(result.query).map((value) => (
            <span key={value}>{value}</span>
          ))}
        </div>
      )}
      {result?.needs_clarification && result.clarification && (
        <ClarificationPanel
          key={JSON.stringify(result.clarification)}
          clarification={result.clarification}
          query={photoMode ? caption : q}
          submit={submit}
        />
      )}
      {!!result?.missing_ids.length && (
        <p className="search-warning">
          Не найдены: {result.missing_ids.join(", ")}
        </p>
      )}
      {!!result?.ambiguous_ids.length && (
        <p className="search-warning">
          Несколько товаров с одинаковым артикулом:{" "}
          {result.ambiguous_ids.join(", ")}. Уточните товар у менеджера.
        </p>
      )}
      {result && !result.needs_clarification && (
        <>
          <div className="section-heading">
            <h2>Результаты поиска</h2>
            <span>Найдено: {result.returned}</span>
          </div>
          <ProductGrid items={result.items} />
          {!result.items.length && (
            <EmptyState
              title={
                photoMode
                  ? "Похожих товаров не найдено."
                  : "Подходящие товары не найдены."
              }
              description={
                photoMode
                  ? "Попробуйте другое фото или измените условия поиска."
                  : "Попробуйте изменить описание."
              }
            />
          )}
        </>
      )}
      {photoMode && !submission && !search.loading && (
        <p className="photo-instruction">
          Выберите фотографию и нажмите «Найти похожее». После перезагрузки
          страницы фотографию нужно выбрать заново.
        </p>
      )}
    </section>
  );
}
