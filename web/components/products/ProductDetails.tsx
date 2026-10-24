import type { Product } from "@/types/api";
import { FavoriteButton } from "@/features/favorites/FavoriteButton";
import { formatPrice } from "@/lib/format";
import { Icon } from "@/components/ui/Icon";

export function ProductDetails({
  product,
  managerUrl,
}: {
  product: Product;
  managerUrl?: string;
}) {
  const details = [
    ["Размеры", product.size],
    ["Цвета", product.colors.join(", ")],
    ["Материалы", product.materials.join(", ")],
    ["Механизм", product.mechanism],
    ["Категория", product.category],
    ["Подкатегория", product.subcategory],
    ["Производитель", product.manufacturer],
    ["Фабрика", product.factory],
    ["Стиль", product.styles.join(", ")],
    ["Комната", product.rooms.join(", ")],
    ["Доставка", product.delivery_time],
  ].filter(([, value]) => value);
  const message = `Здравствуйте! Интересует ${product.name}, артикул ${product.id}.`;
  return (
    <div className="product-details">
      <div className="product-summary">
        <div className="product-labels">
          <span>{product.category}</span>
          {product.hit && <span className="hit-badge">Хит продаж</span>}
        </div>
        <h1>{product.name || product.id}</h1>
        <p className="product-id">Артикул {product.id}</p>
        <p className="detail-price">{formatPrice(product.price)}</p>
        {product.availability && (
          <span className="availability detail-availability">
            {product.availability}
          </span>
        )}
        {!!details.length && (
          <section className="product-specifications">
            <h2>Характеристики</h2>
            <dl className="specifications">
              {details.map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
          </section>
        )}
        {product.description && (
          <section className="product-about">
            <h2>Описание</h2>
            <p>{product.description}</p>
          </section>
        )}
        <div className="product-actions">
          {managerUrl && (
            <a
              className="button"
              target="_blank"
              rel="noopener noreferrer"
              href={`${managerUrl}?${new URLSearchParams({ text: message })}`}
            >
              <Icon name="chat" />
              Связаться с менеджером
            </a>
          )}
          <FavoriteButton id={product.id} name={product.name} large />
        </div>
      </div>
    </div>
  );
}
