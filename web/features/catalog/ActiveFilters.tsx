import Link from "next/link";
import type { CatalogParams } from "@/types/api";
import { buildCatalogQuery, filterCaption } from "./query";
import { Icon } from "@/components/ui/Icon";

export function ActiveFilters({ filters }: { filters: CatalogParams }) {
  const active = Object.entries(filters).filter(
    ([key, value]) => key !== "sort" && key !== "limit" && value !== undefined,
  );
  if (!active.length) return null;
  return (
    <div className="active-filters" aria-label="Выбранные параметры">
      {active.map(([key, value]) => {
        const next = { ...filters };
        delete next[key as keyof CatalogParams];
        const caption = filterCaption(key, value);
        return (
          <Link
            className="filter-chip"
            key={key}
            href={`/catalog?${buildCatalogQuery(next)}`}
            aria-label={`Убрать фильтр: ${caption}`}
          >
            {caption}
            <Icon name="close" />
          </Link>
        );
      })}
      <Link className="clear-filters" href="/catalog">
        Сбросить всё
      </Link>
    </div>
  );
}
