import Image from "next/image";
import Link from "next/link";
import type { FilterValue } from "@/types/api";
import {
  categoryPresentation,
  missingCategoryPresentations,
} from "@/lib/category-assets";
import { formatProductCount } from "@/lib/format";
import { Icon } from "@/components/ui/Icon";

export function Categories({ items }: { items: FilterValue[] }) {
  const categories = [
    ...items.map((item) => ({
      ...categoryPresentation(item.value),
      value: item.value,
      count: item.count,
    })),
    ...missingCategoryPresentations(items.map((item) => item.value)),
  ].sort((a, b) => a.order - b.order);
  return (
    <section className="section container categories-section" id="categories">
      <div className="section-heading">
        <h2>Популярные категории</h2>
        <Link href="/catalog">
          Все категории
          <Icon name="arrow" />
        </Link>
      </div>
      {categories.length ? (
        <div className="category-grid">
          {categories.map((item) => {
            const content = (
              <>
                <div className="category-image">
                  {item.image ? (
                    <Image
                      src={item.image}
                      alt={item.title}
                      fill
                      sizes="(max-width: 600px) 46vw, (max-width: 1024px) 30vw, 16vw"
                    />
                  ) : (
                    <div className="category-fallback">
                      <Icon name="grid" />
                    </div>
                  )}
                </div>
                <div className="category-copy">
                  <h3>{item.title}</h3>
                  <span>
                    {item.count === null
                      ? "Пока нет товаров"
                      : formatProductCount(item.count)}
                  </span>
                  {item.value !== null && <Icon name="arrow" />}
                </div>
              </>
            );
            return item.value === null ? (
              <div
                key={item.title}
                className="category-card category-unavailable"
                aria-disabled="true"
              >
                {content}
              </div>
            ) : (
              <Link
                href={`/catalog?${new URLSearchParams({ category: item.value })}`}
                key={item.value}
                className="category-card"
              >
                {content}
              </Link>
            );
          })}
        </div>
      ) : (
        <div className="soft-panel">
          <p>Категории появятся после загрузки каталога.</p>
          <Link href="/catalog">
            Открыть каталог
            <Icon name="arrow" />
          </Link>
        </div>
      )}
    </section>
  );
}
