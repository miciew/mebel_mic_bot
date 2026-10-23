import Link from "next/link";
import type { Product } from "@/types/api";
import { ProductGrid } from "@/components/products/ProductGrid";
export function Hits({ items }: { items: Product[] }) {
  return (
    <section className="section container">
      <div className="section-heading">
        <div>
          <span className="eyebrow">Обратите внимание</span>
          <h2>Хиты продаж</h2>
        </div>
        <Link href="/catalog?hit=true">Все хиты ↗</Link>
      </div>
      {items.length ? (
        <ProductGrid items={items} />
      ) : (
        <div className="soft-panel">
          <p>Посмотрите актуальную коллекцию мебели в каталоге.</p>
          <Link href="/catalog" className="text-button">
            Перейти к товарам →
          </Link>
        </div>
      )}
    </section>
  );
}
