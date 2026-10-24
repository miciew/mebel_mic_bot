import { test, expect } from "@playwright/test";

test("hero search sends an ID through the unified API", async ({ page }) => {
  await page.goto("/");
  const mainSearch = page.getByRole("search", { name: "Главный поиск мебели" });
  await mainSearch.getByRole("searchbox").fill("MIC00265");
  await mainSearch.getByRole("button", { name: "Найти", exact: true }).click();
  await expect(
    page.getByRole("link", { name: "Невада", exact: true }),
  ).toBeVisible();
  await expect(page.locator(".product-card")).toHaveCount(1);
});

test("model and mixed natural-language conditions use backend search", async ({
  page,
}) => {
  await page.goto("/catalog?q=Анна");
  await expect(page.locator(".product-card")).toHaveCount(2);
  await page
    .getByRole("main")
    .getByRole("searchbox")
    .fill("белая кухня Анна до 80000");
  await page.getByRole("button", { name: "Найти", exact: true }).click();
  await expect(page.locator(".product-card")).toHaveCount(1);
  await expect(page.locator(".product-card")).toContainText("70");
});

test("corner clarification accepts a full corrected query", async ({
  page,
}) => {
  await page.goto("/catalog?q=угловая кухня белая длина от 2 до 2,5 метров");
  await expect(
    page.getByRole("region", { name: "Уточнение поиска" }),
  ).toBeVisible();
  await page
    .getByLabel("Полный запрос")
    .fill("угловая кухня белая длина от 2 до 2,5 метров ширина до 160 см");
  await page.getByRole("button", { name: "Уточнить поиск" }).click();
  await expect(
    page.getByRole("link", { name: "Эстель", exact: true }),
  ).toBeVisible();
});

test("photo and caption are submitted together", async ({ page, request }) => {
  const bytes = await (
    await request.get("http://127.0.0.1:8011/fixture-upload.jpg")
  ).body();
  await page.goto("/catalog?mode=photo");
  await page.getByLabel("Выбрать фотографию мебели").setInputFiles({
    name: "kitchen.jpg",
    mimeType: "image/jpeg",
    buffer: bytes,
  });
  await expect(
    page.getByRole("img", { name: "Выбранная фотография мебели" }),
  ).toBeVisible();
  await page
    .getByRole("main")
    .getByRole("searchbox")
    .fill("белая кухня до 80000");
  await page.getByRole("button", { name: /Найти похожее/ }).click();
  await expect(page.locator(".product-card")).toHaveCount(1);
  await expect(
    page.getByRole("link", { name: "Анна", exact: true }),
  ).toBeVisible();
});
