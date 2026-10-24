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
    .click();
  await form.getByRole("option", { name: /^Шкаф \d+ шт$/ }).click();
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

for (const width of [1440, 390]) {
  test(`filter counts align on the right at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/catalog");
    if (width < 800) await page.getByRole("button", { name: "Фильтры", exact: true }).click();
    const form = page.locator(width < 800 ? ".filter-drawer form" : ".desktop-filters form");
    await form.getByRole("combobox", { name: "Категория", exact: true }).click();
    const counts = form.locator("[role=listbox] .filter-select-count");
    await expect(counts).toHaveCount(4);
    const edges = await counts.evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().right));
    expect(Math.max(...edges) - Math.min(...edges)).toBeLessThan(1);
    for (const count of await counts.allTextContents()) expect(count).toMatch(/^\d+ шт$/);
    await page.screenshot({ path: test.info().outputPath(`filter-${width}.png`) });
    await form.getByRole("option", { name: /^Шкаф \d+ шт$/ }).click();
    await form.getByRole("button", { name: /Показать товары/ }).click();
    await expect(page).toHaveURL(/category=/);
    await expect(page.getByRole("link", { name: "Берёза", exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}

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

for (const width of [1440, 390]) {
  test(`catalog portion renders API summary attributes at ${width}px`, async ({ page }) => {
    // The next portion is client-loaded; the initial SSR response is unchanged.
    await page.route("**/api/products?*cursor*", async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      body.items = body.items.map((item: { id: string }) => ({
        ...item,
        summary_attributes: [
          { label: "Размер", value: "220x90x80x60 см" },
          { label: "Механизм", value: "Дельфин / Выкатной" },
          { label: "Артикул", value: item.id },
        ],
      }));
      await route.fulfill({ response, json: body });
    });
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/catalog");
    await page.locator(".scroll-sentinel").scrollIntoViewIfNeeded();
    await expect(page.locator(".product-card")).toHaveCount(35);
    const attributes = page.locator(".product-card").nth(24).locator(".product-card-attributes");
    await expect(attributes.locator("dt")).toHaveText(["Размер:", "Механизм:", "Артикул:"]);
    await expect(attributes.getByText("220x90x80x60 см", { exact: true })).toBeVisible();
    await expect(attributes.getByText("Дельфин / Выкатной", { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}
