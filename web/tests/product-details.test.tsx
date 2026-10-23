import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { FavoritesProvider } from "@/features/favorites/FavoritesProvider";
import { ProductDetails } from "@/components/products/ProductDetails";
import { product } from "./fixtures";
describe("Product details", () => {
  it("shows available fields, keeps the ID and omits empty specifications", () => {
    render(
      <FavoritesProvider>
        <ProductDetails
          product={product({
            description: "Удобная кухня",
            mechanism: "Подъемный",
          })}
          managerUrl="https://wa.me/70000000000"
        />
      </FavoritesProvider>,
    );
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Анна");
    expect(screen.getByText("Артикул 00125")).toBeInTheDocument();
    expect(screen.getByText("Подъемный")).toBeInTheDocument();
    expect(screen.queryByText("Фабрика")).not.toBeInTheDocument();
    expect(
      screen
        .getByRole("link", { name: /Связаться с менеджером/ })
        .getAttribute("href"),
    ).toContain("00125");
  });
});
