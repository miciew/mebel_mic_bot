import { test, expect } from "@playwright/test";

test("catalog renders server data and appends a second cursor portion", async ({
  page,
}) => {
  await page.goto("/catalog");
  await expect(
    page.getByRole("heading", { name: "Каталог мебели", exact: true }),
  ).toBeVisible();
  await expect(page.locator(".product-card")).toHaveCount(24);
  const ids = await page
    .locator(".product-card h3 a")
    .evaluateAll((links) => links.map((link) => link.getAttribute("href")));
  await page.locator(".scroll-sentinel").scrollIntoViewIfNeeded();
  await expect(page.locator(".product-card")).toHaveCount(35);
  const after = await page
    .locator(".product-card h3 a")
    .evaluateAll((links) => links.map((link) => link.getAttribute("href")));
  expect(new Set(after).size).toBe(35);
  expect(after.slice(0, 24)).toEqual(ids);
});

test("category and dimensions stay in URL and filter on the backend", async ({
  page,
}) => {
  await page.goto("/catalog");
  const form = page.locator(".desktop-filters form");
  await form
    .getByRole("combobox", { name: "Категория", exact: true })
    .selectOption("Шкаф");
  await form.locator(".dimension-details summary").click();
  await form.getByLabel("Ширина от").fill("120");
  await form.getByLabel("Ширина до").fill("180");
  await form.getByRole("button", { name: /Показать товары/ }).click();
  await expect(page).toHaveURL(/min_width_cm=120/);
  await expect(page.locator(".product-card")).toHaveCount(1);
  await expect(
    page.getByRole("link", { name: "Берёза", exact: true }),
  ).toBeVisible();
  await page.reload();
  await expect(page.locator(".product-card")).toHaveCount(1);
});

test("expired cursor automatically reloads once", async ({ page }) => {
  let calls = 0;
  await page.route("**/api/products?*cursor*", (route) => {
    calls++;
    return route.fulfill({
      status: 409,
      contentType: "application/json",
      headers: { "access-control-allow-origin": "http://127.0.0.1:3100" },
      body: JSON.stringify({
        error: { code: "CURSOR_EXPIRED", message: "Обновлено" },
      }),
    });
  });
  await page.goto("/catalog");
  await page.locator(".scroll-sentinel").scrollIntoViewIfNeeded();
  await expect(
    page.getByText("Каталог обновился. Показываем актуальные товары."),
  ).toBeVisible();
  await page.locator(".scroll-sentinel").scrollIntoViewIfNeeded();
  await expect(page.locator(".error-state[role=alert]")).toBeVisible();
  expect(calls).toBe(2);
});
