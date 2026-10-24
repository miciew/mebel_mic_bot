import Link from "next/link";
import type { Product } from "@/types/api";
import { ProductGrid } from "@/components/products/ProductGrid";
import { Icon } from "@/components/ui/Icon";
export function Hits({ items }: { items: Product[] }) {
  return (
    <section className="section container">
      <div className="section-heading">
        <div>
          <h2>Хиты продаж</h2>
        </div>
        <Link href="/catalog?hit=true">
          Смотреть все хиты <Icon name="arrow" />
        </Link>
      </div>
      {items.length ? (
        <ProductGrid items={items} />
      ) : (
        <div className="soft-panel">
          <p>Посмотрите актуальную коллекцию мебели в каталоге.</p>
          <Link href="/catalog" className="text-button">
            Перейти к товарам <Icon name="arrow" />
          </Link>
        </div>
      )}
    </section>
  );
}
