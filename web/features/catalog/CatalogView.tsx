"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import type { CatalogParams, ProductFeed, Sort } from "@/types/api";
import { ProductGrid } from "@/components/products/ProductGrid";
import { Skeletons } from "@/components/ui/Skeletons";
import { ErrorState } from "@/components/ui/ErrorState";
import { EmptyState } from "@/components/ui/EmptyState";
import { Drawer } from "@/components/ui/Drawer";
import { useIntersectionObserver } from "@/hooks/useIntersectionObserver";
import { useCatalogFeed } from "./useCatalogFeed";
import { FilterPanel } from "./FilterPanel";
import { buildCatalogQuery, filterCaption, sorts } from "./query";

export function CatalogView({
  filters,
  initial,
}: {
  filters: CatalogParams;
  initial?: ProductFeed;
}) {
  const router = useRouter();
  const [drawer, setDrawer] = useState(false);
  const feed = useCatalogFeed(filters, initial);
  const target = useIntersectionObserver(
    feed.loadMore,
    feed.has_more && !feed.loading && !feed.error,
  );
  return (
    <div className="catalog-layout">
      <aside className="desktop-filters">
        <FilterPanel filters={filters} />
      </aside>
      <section className="catalog-results" aria-label="Товары каталога">
        <div className="catalog-toolbar">
          <p aria-live="polite">
            {feed.loading && !feed.items.length
              ? "Загружаем каталог…"
              : `Товаров: ${feed.total}`}
          </p>
          <button
            className="button button-secondary mobile-filter-button"
            type="button"
            onClick={() => setDrawer(true)}
          >
            Фильтры
          </button>
          <label className="sort-control">
            <span className="sr-only">Сортировка</span>
            <select
              value={filters.sort ?? "default"}
              onChange={(event) =>
                router.push(
                  `/catalog?${buildCatalogQuery({ ...filters, sort: event.target.value as Sort })}`,
                )
              }
            >
              {Object.entries(sorts).map(([value, title]) => (
                <option key={value} value={value}>
                  {title}
                </option>
              ))}
            </select>
          </label>
        </div>
        {!!Object.keys(filters).filter((key) => key !== "sort").length && (
          <div className="active-filters" aria-label="Выбранные параметры">
            {Object.entries(filters)
              .filter(([key]) => key !== "sort" && key !== "limit")
              .map(([key, value]) => (
                <span key={key}>{filterCaption(key, value)}</span>
              ))}
          </div>
        )}
        {feed.notice && (
          <p className="catalog-notice" role="status">
            {feed.notice}
          </p>
        )}
        <ProductGrid items={feed.items} />
        {feed.loading && <Skeletons count={feed.items.length ? 3 : 6} />}
        {feed.error && <ErrorState message={feed.error} retry={feed.retry} />}
        {!feed.loading && !feed.error && !feed.items.length && (
          <EmptyState
            title="По выбранным параметрам ничего не найдено."
            description="Попробуйте изменить размеры, цену или другие условия."
            href="/catalog"
            action="Сбросить фильтры"
          />
        )}
        <div ref={target} className="scroll-sentinel" />
        {feed.has_more && !feed.error && (
          <div className="load-more">
            <button
              className="button button-secondary"
              type="button"
              disabled={feed.loading}
              onClick={feed.loadMore}
            >
              {feed.loading ? "Загружаем…" : "Показать ещё"}
            </button>
          </div>
        )}
      </section>
      <Drawer open={drawer} close={() => setDrawer(false)}>
        {drawer && (
          <FilterPanel filters={filters} close={() => setDrawer(false)} />
        )}
      </Drawer>
    </div>
  );
}
