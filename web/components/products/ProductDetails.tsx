import type { Product } from "@/types/api";
import { FavoriteButton } from "@/features/favorites/FavoriteButton";
import { formatPrice } from "@/lib/format";

export function ProductDetails({
  product,
  managerUrl,
}: {
  product: Product;
  managerUrl?: string;
}) {
  const details = [
    ["Категория", product.category],
    ["Подкатегория", product.subcategory],
    ["Размеры", product.size],
    ["Цвета", product.colors.join(", ")],
    ["Материалы", product.materials.join(", ")],
    ["Механизм", product.mechanism],
    ["Производитель", product.manufacturer],
    ["Фабрика", product.factory],
    ["Стиль", product.styles.join(", ")],
    ["Комната", product.rooms.join(", ")],
    ["Доставка", product.delivery_time],
  ].filter(([, value]) => value);
  const message = `Здравствуйте! Интересует ${product.name}, артикул ${product.id}.`;
  return (
    <div className="product-details">
      <div className="product-labels">
        {product.hit && <span className="hit-badge">Хит продаж</span>}
        {product.availability && <span>{product.availability}</span>}
      </div>
      <p className="eyebrow">Артикул {product.id}</p>
      <h1>{product.name || product.id}</h1>
      <p className="detail-price">{formatPrice(product.price)}</p>
      <div className="product-actions">
        <FavoriteButton id={product.id} name={product.name} large />
        {managerUrl && (
          <a
            className="button"
            target="_blank"
            rel="noopener noreferrer"
            href={`${managerUrl}?${new URLSearchParams({ text: message })}`}
          >
            Связаться с менеджером ↗
          </a>
        )}
      </div>
      {!!details.length && (
        <dl className="specifications">
          {details.map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {product.description && (
        <section className="product-about">
          <h2>О товаре</h2>
          <p>{product.description}</p>
        </section>
      )}
    </div>
  );
}
