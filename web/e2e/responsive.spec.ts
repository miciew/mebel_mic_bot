import { test, expect } from "@playwright/test";

for (const width of [360, 390, 768, 1024, 1280, 1440]) {
  test(`usable home, catalog and product at ${width}px`, async ({
    page,
  }, info) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/");
    await expect(
      page
        .getByRole("search", { name: "Главный поиск мебели" })
        .getByRole("searchbox"),
    ).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    ).toBe(true);
    if (width === 390 || width === 1440)
      await page.screenshot({
        path: info.outputPath(`home-${width}.png`),
        fullPage: true,
      });
    await page.goto("/catalog");
    await expect(page.locator(".product-card").first()).toBeVisible();
    if (width <= 800) {
      await page.getByRole("button", { name: "Фильтры", exact: true }).click();
      await expect(
        page.getByRole("dialog", { name: "Фильтры каталога" }),
      ).toBeVisible();
      await page.getByRole("button", { name: "Закрыть фильтры" }).click();
    }
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    ).toBe(true);
    await page.goto("/catalog/00125");
    await expect(
      page.getByRole("button", { name: /Добавить в избранное/ }),
    ).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    ).toBe(true);
    if (width === 390 || width === 1440)
      await page.screenshot({
        path: info.outputPath(`product-${width}.png`),
        fullPage: true,
      });
  });
}
