import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Categories } from "@/components/home/Categories";
import { Hero } from "@/components/home/Hero";
import { ContactCTA } from "@/components/home/ContactCTA";
import { categoryPresentation } from "@/lib/category-assets";
import { ActiveFilters } from "@/features/catalog/ActiveFilters";
import { Providers } from "@/app/providers";

describe("Store presentation", () => {
  it.each([
    ["Спальня", "category-bedroom.webp"],
    ["Кухня", "category-kitchen.webp"],
    ["Диван", "category-sofa.webp"],
    ["Шкаф", "category-wardrobe.webp"],
    ["Столы и стулья", "category-tables.webp"],
    ["Гостиная", "category-living.webp"],
  ])("uses the supplied asset for %s", (category, asset) => {
    expect(categoryPresentation(category).image).toBe("/images/" + asset);
  });
  it("keeps all API categories, exact filter values, counts and separate table categories", () => {
    render(
      <Categories
        items={[
          { value: "Столы", count: 2 },
          { value: "Стулья", count: 3 },
          { value: "Неизвестная категория", count: 7 },
          { value: "Спальня", count: 4 },
        ]}
      />,
    );
    const bedroom = screen.getByRole("link", { name: /Спальни/ });
    expect(
      new URL(
        bedroom.getAttribute("href")!,
        "http://localhost",
      ).searchParams.get("category"),
    ).toBe("Спальня");
    expect(within(bedroom).getByText("4 товара")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Выбрать раздел: Столы и стулья"));
    const parts = screen.getByRole("navigation", {
      name: "Разделы: Столы и стулья",
    });
    for (const value of ["Столы", "Стулья"]) {
      const link = within(parts).getByRole("link", {
        name: new RegExp(`^${value}:`),
      });
      expect(
        new URL(
          link.getAttribute("href")!,
          "http://localhost",
        ).searchParams.get("category"),
      ).toBe(value);
    }
    fireEvent.click(screen.getByText("Все категории", { selector: "summary" }));
    const all = screen.getByRole("navigation", { name: "Все категории" });
    expect(within(all).getByText("Неизвестная категория")).toBeInTheDocument();
    expect(within(all).getAllByRole("link")).toHaveLength(5);
  });
  it("uses the provided hero and unique search input IDs", () => {
    render(
      <Providers>
        <Hero />
      </Providers>,
    );
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "Стильная мебель",
    );
    expect(screen.getByRole("img")).toHaveAttribute(
      "src",
      expect.stringContaining("hero-main.webp"),
    );
    expect(
      screen.getByRole("search", { name: "Главный поиск мебели" }),
    ).toBeInTheDocument();
  });
  it("does not invent contacts or commercial promises", () => {
    render(<ContactCTA />);
    expect(screen.getByRole("img")).toHaveAttribute(
      "src",
      expect.stringContaining("showroom-block.webp"),
    );
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(
      screen.queryByText(/бесплатно|гарантия|рассрочка|Ставрополь/i),
    ).not.toBeInTheDocument();
  });
  it("shows a missing prepared category without a fake count or filter link", () => {
    const { container } = render(
      <Categories items={[{ value: "Кухня", count: 3 }]} />,
    );
    expect(container.querySelectorAll(".category-unavailable")).toHaveLength(5);
    expect(container.querySelector("img[alt='Гостиные']")).toHaveAttribute(
      "src",
      expect.stringContaining("category-living.webp"),
    );
    expect(
      screen.queryByRole("link", { name: /Гостиные/ }),
    ).not.toBeInTheDocument();
    expect(screen.getAllByText("Пока нет товаров")).toHaveLength(5);
  });
  it("removes only the selected chip and preserves other filters and sorting", () => {
    render(
      <ActiveFilters
        filters={{
          category: "Шкаф",
          max_price: 150000,
          min_width_cm: 120,
          sort: "price_asc",
        }}
      />,
    );
    const url = new URL(
      screen
        .getByRole("link", { name: "Убрать фильтр: Категория: Шкаф" })
        .getAttribute("href")!,
      "http://localhost",
    );
    expect(url.searchParams.has("category")).toBe(false);
    expect(url.searchParams.get("max_price")).toBe("150000");
    expect(url.searchParams.get("min_width_cm")).toBe("120");
    expect(url.searchParams.get("sort")).toBe("price_asc");
    expect(url.searchParams.has("cursor")).toBe(false);
  });
});
