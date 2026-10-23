import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useCatalogFeed } from "@/features/catalog/useCatalogFeed";
import { getProducts } from "@/lib/api/products";
import { ApiRequestError } from "@/lib/api/client";
import { feed, product } from "./fixtures";
vi.mock("@/lib/api/products", () => ({ getProducts: vi.fn() }));
const get = vi.mocked(getProducts);
beforeEach(() => get.mockReset());
describe("Infinite catalog feed", () => {
  it("appends the next cursor portion and preserves total", async () => {
    get
      .mockResolvedValueOnce(
        feed([product()], { total: 2, has_more: true, next_cursor: "first" }),
      )
      .mockResolvedValueOnce(feed([product({ id: "MIC2" })], { total: 2 }));
    const { result } = renderHook(() => useCatalogFeed({}));
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    act(() => result.current.loadMore());
    await waitFor(() => expect(result.current.items).toHaveLength(2));
    expect(result.current.total).toBe(2);
    expect(get.mock.calls[1][1]).toBe("first");
  });
  it("restarts once on expiration and replaces old items", async () => {
    const initial = feed([product()], {
      total: 4,
      has_more: true,
      next_cursor: "old",
    });
    get
      .mockRejectedValueOnce(
        new ApiRequestError(409, "CURSOR_EXPIRED", "Обновлено"),
      )
      .mockResolvedValueOnce(
        feed([product({ id: "new" })], {
          total: 4,
          has_more: true,
          next_cursor: "fresh",
        }),
      )
      .mockRejectedValueOnce(
        new ApiRequestError(409, "CURSOR_EXPIRED", "Обновлено"),
      );
    const { result } = renderHook(() => useCatalogFeed({}, initial));
    act(() => result.current.loadMore());
    await waitFor(() => expect(result.current.items[0]?.id).toBe("new"));
    expect(get).toHaveBeenCalledTimes(2);
    act(() => result.current.loadMore());
    await waitFor(() => expect(result.current.error).toBeTruthy());
    expect(get).toHaveBeenCalledTimes(3);
  });
  it("aborts old requests on filter changes and ignores late responses", async () => {
    let resolve: (value: ReturnType<typeof feed>) => void = () => {};
    get
      .mockImplementationOnce(
        () =>
          new Promise((done) => {
            resolve = done;
          }),
      )
      .mockResolvedValueOnce(feed([product({ id: "filtered" })]));
    const { result, rerender } = renderHook(
      ({ color }) => useCatalogFeed({ color }),
      { initialProps: { color: "белый" } },
    );
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    const signal = get.mock.calls[0][2];
    rerender({ color: "серый" });
    await waitFor(() => expect(result.current.items[0]?.id).toBe("filtered"));
    expect(signal?.aborted).toBe(true);
    await act(async () => resolve(feed([product({ id: "stale" })])));
    expect(result.current.items[0]?.id).toBe("filtered");
  });
});
