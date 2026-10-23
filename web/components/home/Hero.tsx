import Link from "next/link";
import type { Product } from "@/types/api";
import { SearchForm } from "@/features/search/SearchForm";
import { ProductImage } from "@/components/products/ProductImage";
import { productHref } from "@/lib/format";

export function Hero({ product }: { product?: Product }) {
  return (
    <section className="hero container">
      <div className="hero-copy">
        <span className="eyebrow">Миц Мебель · пространство для жизни</span>
        <h1>
          Ваш дом.
          <br />
          <em>Ваш характер.</em>
        </h1>
        <p className="hero-description">
          Мебель, в которой удобно жить. Найдём ваш вариант по модели, артикулу,
          описанию или фотографии.
        </p>
        <SearchForm />
        <div className="hero-bottom">
          <span>Кухни · Диваны · Шкафы · Спальни</span>
          <Link href="/catalog">Весь каталог ↗</Link>
        </div>
      </div>
      <div className="hero-art">
        <div className="hero-image">
          <ProductImage
            src={product?.photos[0]}
            name={product?.name ?? "Мебель для вашего дома"}
            eager
          />
        </div>
        <span className="hero-stamp">
          Создайте
          <br />
          свой уют
        </span>
        {product && (
          <Link href={productHref(product.id)} className="hero-product">
            <span>
              <small>{product.category}</small>
              <strong>{product.name}</strong>
            </span>
            <span aria-hidden="true">↗</span>
          </Link>
        )}
        <span className="hero-art-caption">
          Вещи, которые становятся частью вашей жизни.
        </span>
      </div>
    </section>
  );
}
