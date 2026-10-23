import Link from "next/link";
import type { FilterValue } from "@/types/api";
export function Categories({ items }: { items: FilterValue[] }) {
  return (
    <section className="section container">
      <div className="section-heading">
        <div>
          <span className="eyebrow">Для каждой комнаты</span>
          <h2>С чего начнём?</h2>
        </div>
        <Link href="/catalog">Все товары ↗</Link>
      </div>
      {items.length ? (
        <div className="category-grid">
          {items.map((item, index) => (
            <Link
              href={`/catalog?${new URLSearchParams({ category: item.value })}`}
              key={item.value}
              className="category-card"
            >
              <span className="category-number">
                {String(index + 1).padStart(2, "0")}
              </span>
              <h3>{item.value}</h3>
              <span>
                {item.count} товаров <b aria-hidden="true">↗</b>
              </span>
            </Link>
          ))}
        </div>
      ) : (
        <p className="muted">
          Категории появятся после загрузки каталога.{" "}
          <Link href="/catalog">Открыть каталог →</Link>
        </p>
      )}
    </section>
  );
}
