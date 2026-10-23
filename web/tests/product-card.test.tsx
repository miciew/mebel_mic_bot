import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { FavoritesProvider } from "@/features/favorites/FavoritesProvider";
import { ProductCard } from "@/components/products/ProductCard";
import { product } from "./fixtures";

describe("ProductCard", () => {
  it("shows a string ID link, price, category and hit", () => {
    render(
      <FavoritesProvider>
        <ProductCard product={product()} />
      </FavoritesProvider>,
    );
    expect(screen.getByRole("link", { name: "Анна" })).toHaveAttribute(
      "href",
      "/catalog/00125",
    );
    expect(screen.getByText(/70.*000/)).toBeInTheDocument();
    expect(screen.getByText("Хит")).toBeInTheDocument();
  });
  it("does not turn a null price into zero", () => {
    render(
      <FavoritesProvider>
        <ProductCard product={product({ price: null })} />
      </FavoritesProvider>,
    );
    expect(screen.getByText("Цену уточнит менеджер")).toBeInTheDocument();
  });
  it("has a placeholder for missing and broken photos", () => {
    const { rerender } = render(
      <FavoritesProvider>
        <ProductCard product={product()} />
      </FavoritesProvider>,
    );
    expect(screen.getByRole("img").getAttribute("src")).toMatch(
      /\/product-placeholder\.svg$/,
    );
    rerender(
      <FavoritesProvider>
        <ProductCard
          product={product({ photos: ["https://example.test/broken.jpg"] })}
        />
      </FavoritesProvider>,
    );
    fireEvent.error(screen.getByRole("img"));
    expect(screen.getByRole("img").getAttribute("src")).toMatch(
      /\/product-placeholder\.svg$/,
    );
  });
});
