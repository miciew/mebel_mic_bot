import Link from "next/link";
import type { Product } from "@/types/api";
import { formatPrice, productHref } from "@/lib/format";
import { FavoriteButton } from "@/features/favorites/FavoriteButton";
import { ProductImage } from "./ProductImage";

export function ProductCard({ product }: { product: Product }) {
  const image = product.photos.find(
    (url) => !/\.(mp4|mov|avi|webm)(?:\?|$)/i.test(url),
  );
  return (
    <article className="product-card">
      <div className="product-visual">
        <Link
          href={productHref(product.id)}
          aria-label={`Открыть ${product.name || product.id}`}
        >
          <ProductImage src={image} name={product.name} />
        </Link>
        {product.hit && <span className="hit-badge">Хит</span>}
        <FavoriteButton id={product.id} name={product.name} />
      </div>
      <div className="product-info">
        <span className="product-category">
          {product.category || "Мебель"}
          {product.subcategory ? ` · ${product.subcategory}` : ""}
        </span>
        <h3>
          <Link href={productHref(product.id)}>
            {product.name || product.id}
          </Link>
        </h3>
        <p className="product-description">
          {[product.size, product.colors.join(", "), product.mechanism]
            .filter(Boolean)
            .join(" · ") || `Артикул ${product.id}`}
        </p>
        <div className="product-card-bottom">
          <p
            className={`price ${product.price === null ? "price-on-request" : ""}`}
          >
            {formatPrice(product.price)}
          </p>
          {product.availability && (
            <span className="availability">{product.availability}</span>
          )}
        </div>
      </div>
    </article>
  );
}
