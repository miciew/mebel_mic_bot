import { test, expect } from "@playwright/test";
test("product page shows current data, media, specs and leading-zero ID", async ({
  page,
}) => {
  await page.goto("/catalog/00125");
  await expect(
    page.getByRole("heading", { level: 1, name: "Анна" }),
  ).toBeVisible();
  await expect(page.getByText("Артикул 00125")).toBeVisible();
  await expect(page.getByText("220x60x90x55", { exact: true })).toBeVisible();
  await expect(page.locator(".gallery-main img")).toBeVisible();
  await page.goto("/catalog/MIC404");
  await expect(
    page.getByRole("heading", { name: "Товар больше недоступен" }),
  ).toBeVisible();
});

test("catalog null price is an explicit request to the manager", async ({
  page,
}) => {
  await page.goto("/catalog/WARDROBE");
  await expect(page.getByText("Цену уточнит менеджер")).toBeVisible();
});
