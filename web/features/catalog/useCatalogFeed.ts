"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import type { CatalogParams, ProductFeed } from "@/types/api";
import { getProducts } from "@/lib/api/products";
import { ApiRequestError, errorMessage, isAbort } from "@/lib/api/client";
import { buildCatalogQuery, parseCatalogSearchParams } from "./query";

export function useCatalogFeed(filters: CatalogParams, initial?: ProductFeed) {
  const key = buildCatalogQuery(filters);
  const [feed, setFeed] = useState<ProductFeed>(
    initial ?? { items: [], total: 0, next_cursor: null, has_more: false },
  );
  const [loading, setLoading] = useState(!initial);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const controller = useRef<AbortController | null>(null);
  const busy = useRef(false),
    revision = useRef(0),
    restarts = useRef(0);
  const load = useCallback(
    async (cursor: string | null = null, reset = false) => {
      if (busy.current && !reset) return;
      controller.current?.abort();
      const active = new AbortController();
      controller.current = active;
      const version = ++revision.current;
      busy.current = true;
      setLoading(true);
      setError("");
      if (reset)
        setFeed({ items: [], total: 0, next_cursor: null, has_more: false });
      const query = new URLSearchParams(key);
      const params = {
        ...parseCatalogSearchParams(query),
        limit: Number(query.get("limit") ?? 24),
      };
      try {
        let result: ProductFeed;
        try {
          result = await getProducts(params, cursor, active.signal);
        } catch (error) {
          if (
            !(error instanceof ApiRequestError) ||
            error.code !== "CURSOR_EXPIRED" ||
            !cursor ||
            restarts.current >= 1
          )
            throw error;
          restarts.current++;
          setNotice("Каталог обновился. Показываем актуальные товары.");
          setFeed({ items: [], total: 0, next_cursor: null, has_more: false });
          result = await getProducts(params, null, active.signal);
          cursor = null;
        }
        if (version !== revision.current || active.signal.aborted) return;
        setFeed((previous) => ({
          ...result,
          items: cursor ? [...previous.items, ...result.items] : result.items,
        }));
      } catch (error) {
        if (
          !isAbort(error) &&
          !active.signal.aborted &&
          version === revision.current
        )
          setError(errorMessage(error));
      } finally {
        if (version === revision.current) {
          busy.current = false;
          setLoading(false);
        }
      }
    },
    [key],
  );
  useEffect(() => {
    restarts.current = 0;
    let active = true;
    if (!initial)
      void Promise.resolve().then(() => {
        if (active) return load(null, true);
      });
    return () => {
      active = false;
      controller.current?.abort();
      busy.current = false;
    };
    // CatalogView is keyed by the canonical filter query; initial belongs to that mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);
  const loadMore = useCallback(() => {
    if (feed.has_more && feed.next_cursor) void load(feed.next_cursor);
  }, [feed.has_more, feed.next_cursor, load]);
  const retry = useCallback(() => {
    restarts.current = 0;
    setNotice("");
    void load(null, true);
  }, [load]);
  return { ...feed, loading, error, notice, loadMore, retry };
}
