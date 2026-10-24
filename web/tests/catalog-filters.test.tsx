import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { FilterPanel } from "@/features/catalog/FilterPanel";
import { filters, json } from "./fixtures";
import { router } from "./setup";
describe("Catalog filters", () => {
  it("applies category and dimensions through the URL", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockImplementation((url: string) =>
          Promise.resolve(
            json(url.includes("/categories") ? filters.categories : filters),
          ),
        ),
    );
    render(<FilterPanel filters={{}} />);
    await userEvent.click(screen.getByRole("combobox", { name: "Категория" }));
    await waitFor(() =>
      expect(screen.getByRole("option", { name: "Шкаф 1 шт" })).toBeInTheDocument(),
    );
    await userEvent.click(screen.getByRole("option", { name: "Шкаф 1 шт" }));
    await userEvent.click(screen.getByText("Размеры", { selector: "summary" }));
    await userEvent.type(screen.getByLabelText("Ширина от"), "120");
    await userEvent.type(screen.getByLabelText("Ширина до"), "180");
    await userEvent.click(
      screen.getByRole("button", { name: /Показать товары/ }),
    );
    const url = new URL(router.push.mock.calls[0][0], "http://localhost");
    expect(url.searchParams.get("category")).toBe("Шкаф");
    expect(url.searchParams.get("min_width_cm")).toBe("120");
    expect(url.searchParams.get("max_width_cm")).toBe("180");
    expect(url.searchParams.has("cursor")).toBe(false);
  });
});
