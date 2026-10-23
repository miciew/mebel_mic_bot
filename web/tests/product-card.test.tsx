import { fireEvent, render, screen, within } from "@testing-library/react";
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
  it("shows configured summary attributes in order without repeating primary fields", () => {
    const { container } = render(
      <FavoritesProvider>
        <ProductCard product={product({ summary_attributes: [
          { label: "Размер", value: "220x60x90 см" },
          { label: "Цвет", value: "белый" },
          { label: "Материал", value: "МДФ, ЛДСП" },
          { label: "Название", value: "Анна" },
          { label: "Цена", value: "70000 ₽" },
          { label: "Категория", value: "Кухня" },
          { label: "Наличие", value: "Под заказ" },
          { label: "Фабрика", value: "" },
        ] })} />
      </FavoritesProvider>,
    );
    const list = container.querySelector(".product-card-attributes")!;
    expect(Array.from(list.querySelectorAll("dt"), (item) => item.textContent)).toEqual([
      "Размер:", "Цвет:", "Материал:",
    ]);
    expect(within(list as HTMLElement).getByText("220x60x90 см")).toBeInTheDocument();
    expect(within(list as HTMLElement).getByText("МДФ, ЛДСП")).toBeInTheDocument();
    expect(screen.getAllByText("Анна")).toHaveLength(1);
    expect(screen.getAllByText("Под заказ")).toHaveLength(1);
  });

  it("does not show an empty characteristics block with an older API or empty selection", () => {
    const { container, rerender } = render(
      <FavoritesProvider><ProductCard product={product()} /></FavoritesProvider>,
    );
    expect(container.querySelector(".product-card-attributes")).toBeNull();
    rerender(<FavoritesProvider><ProductCard product={product({ summary_attributes: [] })} /></FavoritesProvider>);
    expect(container.querySelector(".product-card-attributes")).toBeNull();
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
