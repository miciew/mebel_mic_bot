import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { FilterSelect } from "@/features/catalog/FilterSelect";

const options = [
  { value: "Диван", count: 45 },
  { value: "Кровать", count: 2 },
  { value: "Кухня", count: 190 },
];

describe("FilterSelect", () => {
  it("shows counts with units and submits only the original value", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <form><FilterSelect name="category" label="Категория" options={options} /></form>,
    );
    const trigger = screen.getByRole("combobox", { name: "Категория" });
    await user.click(trigger);
    const kitchen = screen.getByRole("option", { name: "Кухня 190 шт" });
    expect(within(kitchen).getByText("190 шт")).toHaveClass("filter-select-count");
    await user.click(kitchen);
    expect(trigger).toHaveTextContent("Кухня 190 шт");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(new FormData(container.querySelector("form")!).get("category")).toBe("Кухня");
    await user.click(trigger);
    await user.click(screen.getByRole("option", { name: "Все варианты" }));
    expect(new FormData(container.querySelector("form")!).get("category")).toBe("");
  });

  it("supports arrows, Home, End, typeahead and Enter without submitting the form", async () => {
    const user = userEvent.setup();
    render(<FilterSelect name="category" label="Категория" options={options} />);
    const trigger = screen.getByRole("combobox");
    trigger.focus();
    await user.keyboard("{ArrowDown}{End}{ArrowUp}{Enter}");
    expect(trigger).toHaveTextContent("Кровать 2 шт");
    await user.keyboard("{Home}{Enter}");
    expect(trigger).toHaveTextContent("Все варианты");
    await user.keyboard("Див{Enter}");
    expect(trigger).toHaveTextContent("Диван 45 шт");
    expect(trigger).toHaveFocus();
  });

  it("dismisses on Escape, Tab and outside clicks without changing the selection", async () => {
    const user = userEvent.setup();
    render(<><FilterSelect name="category" label="Категория" defaultValue="Кухня" options={options} /><button>Дальше</button></>);
    const trigger = screen.getByRole("combobox");
    await user.click(trigger);
    await user.keyboard("{Home}{Escape}");
    expect(trigger).toHaveTextContent("Кухня 190 шт");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    await user.click(trigger);
    await user.tab();
    expect(screen.getByRole("button", { name: "Дальше" })).toHaveFocus();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    await user.click(trigger);
    await user.click(screen.getByRole("button", { name: "Дальше" }));
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  it("preserves a URL value when facets are missing, then displays its loaded count", async () => {
    const { container, rerender } = render(
      <form><FilterSelect name="category" label="Категория" defaultValue="Кухня" /></form>,
    );
    expect(screen.getByRole("combobox")).toHaveTextContent("Кухня");
    expect(new FormData(container.querySelector("form")!).get("category")).toBe("Кухня");
    rerender(<form><FilterSelect name="category" label="Категория" defaultValue="Кухня" options={options} /></form>);
    expect(screen.getByRole("combobox")).toHaveTextContent("Кухня 190 шт");
  });
});
