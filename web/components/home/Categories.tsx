import Image from "next/image";
import Link from "next/link";
import type { FilterValue } from "@/types/api";
import { categoryTiles } from "@/lib/category-assets";
import { formatProductCount } from "@/lib/format";
import { Icon } from "@/components/ui/Icon";
export function Categories({ items }: { items: FilterValue[] }) {
  const tiles = categoryTiles(items);
  const href = (value: string) =>
    `/catalog?${new URLSearchParams({ category: value })}`;
  return (
    <section className="section container categories-section" id="categories">
      <div className="section-heading">
        <h2>Популярные категории</h2>
        <details className="categories-menu">
          <summary>
            Все категории
            <Icon name="arrow" />
          </summary>
          <nav aria-label="Все категории">
            <Link href="/catalog">Открыть весь каталог</Link>
            {items.map((item) => (
              <Link key={item.value} href={href(item.value)}>
                {item.value}
                <span>{formatProductCount(item.count)}</span>
              </Link>
            ))}
          </nav>
        </details>
      </div>
      {tiles.length ? (
        <div className="category-grid">
          {tiles.map((tile) => {
            const count = tile.members.reduce(
              (total, item) => total + item.count,
              0,
            );
            const photo = (
              <div className="category-image">
                <Image
                  src={tile.image}
                  alt={tile.title}
                  fill
                  sizes="(max-width: 600px) 46vw, (max-width: 1023px) 30vw, 15vw"
                />
              </div>
            );
            const copy = (
              <div className="category-copy">
                <h3>{tile.title}</h3>
                <span>
                  {tile.members.length
                    ? formatProductCount(count)
                    : "Пока нет товаров"}
                </span>
                {tile.members.length === 1 && <Icon name="arrow" />}
              </div>
            );
            if (tile.members.length === 1)
              return (
                <Link
                  className="category-card"
                  key={tile.title}
                  href={href(tile.members[0].value)}
                >
                  {photo}
                  {copy}
                </Link>
              );
            return (
              <div
                key={tile.title}
                className={`category-card ${tile.members.length ? "category-group" : "category-unavailable"}`}
                aria-disabled={tile.members.length ? undefined : true}
              >
                {photo}
                {copy}
                {tile.members.length > 1 && (
                  <details className="category-choices">
                    <summary aria-label={`Выбрать раздел: ${tile.title}`}>
                      <Icon name="arrow" />
                    </summary>
                    <nav aria-label={`Разделы: ${tile.title}`}>
                      {tile.members.map((item) => (
                        <Link
                          key={item.value}
                          href={href(item.value)}
                          aria-label={`${item.value}: ${formatProductCount(item.count)}`}
                        >
                          {item.value}
                          <Icon name="arrow" />
                        </Link>
                      ))}
                    </nav>
                  </details>
                )}
              </div>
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
