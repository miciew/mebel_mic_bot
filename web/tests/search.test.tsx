import {
  act,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { Providers } from "@/app/providers";
import { SearchResults } from "@/features/search/SearchResults";
import { useUnifiedSearch } from "@/features/search/useUnifiedSearch";
import { product, search, json } from "./fixtures";
import { router } from "./setup";

describe("Unified text search", () => {
  it("sends the complete text to the backend and shows results", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(
        json(
          search([product()], { query: { category: "кухня", color: "белый" } }),
        ),
      );
    vi.stubGlobal("fetch", fetch);
    render(
      <Providers>
        <SearchResults q="кухня Анна белая до 150000" photoMode={false} />
      </Providers>,
    );
    expect(
      await screen.findByRole("link", { name: "Анна" }),
    ).toBeInTheDocument();
    const url = new URL(String(fetch.mock.calls[0][0]));
    expect(url.searchParams.get("q")).toBe("кухня Анна белая до 150000");
  });
  it("shows ID missing and ambiguous messages alongside good matches", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          json(
            search([product()], {
              missing_ids: ["MIC404"],
              ambiguous_ids: ["MIC2"],
            }),
          ),
        ),
    );
    render(
      <Providers>
        <SearchResults q="00125 MIC404 MIC2" photoMode={false} />
      </Providers>,
    );
    expect(await screen.findByText(/Не найдены: MIC404/)).toBeInTheDocument();
    expect(
      screen.getByText(/Несколько товаров с одинаковым артикулом: MIC2/),
    ).toBeInTheDocument();
  });
  it("shows clarification options and sends an explicit interpretation", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        json(
          search([], {
            needs_clarification: true,
            clarification: {
              type: "model_or_category",
              field: null,
              message: "Это категория или модель?",
              options: ["category", "model"],
              data: {},
            },
          }),
        ),
      ),
    );
    render(
      <Providers>
        <SearchResults q="кухня" photoMode={false} />
      </Providers>,
    );
    await user.click(
      await screen.findByRole("button", { name: "Искать модель" }),
    );
    const url = new URL(router.push.mock.calls[0][0], "http://localhost");
    expect(url.searchParams.get("q")).toBe("кухня");
    expect(url.searchParams.get("interpretation")).toBe("model");
  });
  it("passes a category choice without parsing the model name in JS", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        json(
          search([], {
            needs_clarification: true,
            clarification: {
              type: "model_category",
              field: "category",
              message: "Выберите категорию",
              options: ["кухня"],
              data: {},
            },
          }),
        ),
      ),
    );
    render(
      <Providers>
        <SearchResults q="Анна" photoMode={false} />
      </Providers>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "кухня" }));
    expect(String(router.push.mock.calls[0][0])).toContain("category_choice=");
  });
  it("aborts an old query and ignores a late answer", async () => {
    let release: (value: Response) => void = () => {};
    const fetch = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise((done) => {
            release = done;
          }),
      )
      .mockResolvedValueOnce(json(search([product({ id: "current" })])));
    vi.stubGlobal("fetch", fetch);
    const { result, rerender } = renderHook(
      ({ q }) => useUnifiedSearch(q, false, null),
      { initialProps: { q: "старый" } },
    );
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    const signal = (fetch.mock.calls[0][1] as RequestInit).signal;
    rerender({ q: "новый" });
    await waitFor(() =>
      expect(result.current.result?.items[0].id).toBe("current"),
    );
    expect(signal?.aborted).toBe(true);
    await act(async () => release(json(search([product({ id: "stale" })]))));
    expect(result.current.result?.items[0].id).toBe("current");
  });
});
