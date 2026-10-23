import Link from "next/link";
import type { Metadata } from "next";
import type { Interpretation } from "@/types/api";
import { CatalogView } from "@/features/catalog/CatalogView";
import { SearchResults } from "@/features/search/SearchResults";
import { SearchForm } from "@/features/search/SearchForm";
import { EmptyState } from "@/components/ui/EmptyState";
import {
  parseCatalogSearchParams,
  buildCatalogQuery,
} from "@/features/catalog/query";
import { getProducts } from "@/lib/api/products";
import { siteConfig } from "@/lib/site-config";

type Params = Record<string, string | string[] | undefined>;
export const dynamic = "force-dynamic";
export async function generateMetadata({
  searchParams,
}: {
  searchParams: Promise<Params>;
}): Promise<Metadata> {
  const params = await searchParams;
  const search = !!params.q || params.mode === "photo";
  const { origin } = siteConfig();
  return {
    title: search ? "Поиск мебели" : "Каталог мебели",
    robots: search ? { index: false, follow: true } : undefined,
    alternates: origin ? { canonical: `${origin}/catalog` } : undefined,
  };
}
export default async function CatalogPage({
  searchParams,
}: {
  searchParams: Promise<Params>;
}) {
  const values = await searchParams;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values))
    if (value !== undefined)
      params.set(key, Array.isArray(value) ? value[0] : value);
  const q = params.get("q")?.trim() ?? "",
    photoMode = params.get("mode") === "photo";
  const choice = params.get("interpretation");
  const interpretation: Interpretation | undefined =
    choice === "category" || choice === "model" ? choice : undefined;
  let content;
  if (q || photoMode)
    content = (
      <SearchResults
        q={q}
        photoMode={photoMode}
        interpretation={interpretation}
        categoryChoice={params.get("category_choice") ?? undefined}
      />
    );
  else {
    let filters,
      invalid = "";
    try {
      filters = parseCatalogSearchParams(params);
    } catch (error) {
      invalid = error instanceof Error ? error.message : "Некорректные фильтры";
    }
    if (filters) {
      const initial = await getProducts(filters).catch(() => undefined);
      content = (
        <>
          <div className="catalog-search">
            <SearchForm />
          </div>
          <CatalogView
            key={buildCatalogQuery(filters)}
            filters={filters}
            initial={initial}
          />
        </>
      );
    } else
      content = (
        <EmptyState
          title="Проверьте параметры каталога"
          description={invalid}
          href="/catalog"
          action="Сбросить фильтры"
        />
      );
  }
  return (
    <div className="container page-content">
      <nav className="breadcrumbs" aria-label="Хлебные крошки">
        <Link href="/">Главная</Link>
        <span>/</span>
        <span>{q || photoMode ? "Поиск" : "Каталог"}</span>
      </nav>
      <div className="page-heading" id="search">
        <span className="eyebrow">Найдите своё</span>
        <h1>{q || photoMode ? "Поиск мебели" : "Каталог мебели"}</h1>
        <p>От любимой модели до точного размера — всё в одном месте.</p>
      </div>
      {content}
    </div>
  );
}
