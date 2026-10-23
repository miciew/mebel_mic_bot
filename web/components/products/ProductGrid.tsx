import type { Product } from "@/types/api";
import { ProductCard } from "./ProductCard";
export function ProductGrid({ items }: { items: Product[] }) {
  return (
    <div className="product-grid">
      {items.map((product, index) => (
        <ProductCard key={`${product.id}:${index}`} product={product} />
      ))}
    </div>
  );
}
