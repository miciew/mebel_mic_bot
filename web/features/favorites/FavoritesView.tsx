"use client";
import { useEffect, useState } from "react";
import type { Product } from "@/types/api";
import { searchProducts } from "@/lib/api/search";
import { errorMessage, isAbort } from "@/lib/api/client";
import { ProductGrid } from "@/components/products/ProductGrid";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/ErrorState";
import { Skeletons } from "@/components/ui/Skeletons";
import { useFavorites } from "./useFavorites";
import { favoriteQueries } from "./storage";

export function FavoritesView() {
  const { ids, ready, persistent, remove } = useFavorites();
  const [items, setItems] = useState<Product[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [ambiguous, setAmbiguous] = useState<string[]>([]);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!ready) return;
    const controller = new AbortController();
    async function load() {
      setLoading(true);
      setError("");
      const found: Product[] = [],
        missing: string[] = [],
        conflicts: string[] = [];
      try {
        // Sequential batches respect the existing bounded text-search runner.
        for (const query of favoriteQueries(ids)) {
          const result = await searchProducts(query, controller.signal);
          if (controller.signal.aborted) return;
          if (result.needs_clarification)
            throw new Error("Unexpected ID clarification");
          found.push(...result.items);
          missing.push(...result.missing_ids);
          conflicts.push(...result.ambiguous_ids);
        }
        if (!controller.signal.aborted) {
          setItems(found);
          setAmbiguous(conflicts);
          if (missing.length) remove(missing);
        }
      } catch (error) {
        if (!isAbort(error) && !controller.signal.aborted)
          setError(errorMessage(error));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [ids, ready, remove, retry]);
  const keys = new Set(ids.map((id) => id.toLocaleLowerCase("ru")));
  const displayed = items.filter((item) =>
    keys.has(item.id.toLocaleLowerCase("ru")),
  );
  return (
    <section>
      {!persistent && (
        <p role="status" className="search-warning">
          Браузер не разрешил сохранение. Избранное доступно до закрытия
          страницы.
        </p>
      )}
      {loading && <Skeletons />}
      {error && (
        <ErrorState
          message={error}
          retry={() => setRetry((value) => value + 1)}
        />
      )}
      {!!ambiguous.length && (
        <p className="search-warning">
          Уточните у менеджера товары с артикулами: {ambiguous.join(", ")}.
        </p>
      )}
      {!loading && !error && displayed.length === 0 && (
        <EmptyState
          title="В избранном пока ничего нет."
          description="Нажмите на сердечко рядом с понравившейся мебелью — она появится здесь."
          href="/catalog"
        />
      )}
      <ProductGrid items={displayed} />
    </section>
  );
}
