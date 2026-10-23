import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { FavoritesProvider } from "@/features/favorites/FavoritesProvider";
import { FavoriteButton } from "@/features/favorites/FavoriteButton";
import { FavoritesView } from "@/features/favorites/FavoritesView";
import {
  FAVORITES_KEY,
  favoriteQueries,
  readFavorites,
} from "@/features/favorites/storage";
import { product, search, json } from "./fixtures";

describe("Favorites", () => {
  it("supports keyboard toggling, aria state, IDs-only persistence and reload", async () => {
    const user = userEvent.setup();
    const { unmount } = render(
      <FavoritesProvider>
        <FavoriteButton id="00125" name="Анна" />
      </FavoritesProvider>,
    );
    const button = screen.getByRole("button", { name: /Добавить в избранное/ });
    button.focus();
    await user.keyboard("{Enter}");
    expect(button).toHaveAttribute("aria-pressed", "true");
    expect(JSON.parse(localStorage.getItem(FAVORITES_KEY)!)).toEqual(["00125"]);
    unmount();
    render(
      <FavoritesProvider>
        <FavoriteButton id="00125" name="Анна" />
      </FavoritesProvider>,
    );
    expect(screen.getByRole("button")).toHaveAttribute("aria-pressed", "true");
  });
  it("loads current data and removes missing IDs only after successful response", async () => {
    localStorage.setItem(FAVORITES_KEY, JSON.stringify(["00125", "deleted"]));
    const fetch = vi
      .fn()
      .mockResolvedValue(
        json(search([product()], { missing_ids: ["deleted"] })),
      );
    vi.stubGlobal("fetch", fetch);
    render(
      <FavoritesProvider>
        <FavoritesView />
      </FavoritesProvider>,
    );
    expect(
      await screen.findByRole("link", { name: "Анна" }),
    ).toBeInTheDocument();
    await waitFor(() => expect(readFavorites()).toEqual(["00125"]));
    expect(String(fetch.mock.calls[0][0])).toContain("%2300125");
  });
  it("does not clear favorites when API is unavailable", async () => {
    localStorage.setItem(FAVORITES_KEY, JSON.stringify(["00125"]));
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          json(
            {
              error: {
                code: "CATALOG_UNAVAILABLE",
                message: "Каталог недоступен",
              },
            },
            503,
          ),
        ),
    );
    render(
      <FavoritesProvider>
        <FavoritesView />
      </FavoritesProvider>,
    );
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(readFavorites()).toEqual(["00125"]);
  });
  it("syncs changes from another tab", async () => {
    render(
      <FavoritesProvider>
        <FavoriteButton id="00125" name="Анна" />
      </FavoritesProvider>,
    );
    act(() => {
      localStorage.setItem(FAVORITES_KEY, '["00125"]');
      window.dispatchEvent(new StorageEvent("storage", { key: FAVORITES_KEY }));
    });
    expect(screen.getByRole("button")).toHaveAttribute("aria-pressed", "true");
  });
  it("handles corrupt storage and splits large ID batches", () => {
    localStorage.setItem(FAVORITES_KEY, "{broken");
    expect(readFavorites()).toEqual([]);
    const queries = favoriteQueries(
      Array.from({ length: 400 }, (_, index) => `MIC${index}`),
    );
    expect(queries.length).toBeGreaterThan(1);
    expect(
      queries.every((value) => value.length <= 950 && value.startsWith("#")),
    ).toBe(true);
  });
});
