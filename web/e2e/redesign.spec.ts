import { test, expect } from "@playwright/test";

const assets = [
  "hero-main",
  "category-bedroom",
  "category-kitchen",
  "category-sofa",
  "category-wardrobe",
  "category-tables",
  "category-living",
  "selection-block",
  "showroom-block",
];
async function noOverflow(page: import("@playwright/test").Page) {
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
}
test("all supplied WEBP assets load and the homepage uses optimized local images", async ({
  page,
  request,
}) => {
  for (const name of assets) {
    const response = await request.get("/images/" + name + ".webp");
    expect(response.status()).toBe(200);
    expect(response.headers()["content-type"]).toContain("image/webp");
  }
  await page.goto("/");
  const hero = page.locator(".hero-image img");
  await expect
    .poll(() => hero.evaluate((img) => (img as HTMLImageElement).naturalWidth))
    .toBeGreaterThan(0);
  await expect(hero).toHaveAttribute("src", /hero-main.webp/);
  expect(await hero.getAttribute("src")).toContain("/_next/image");
  for (const selector of [".selection-image", ".showroom-image"]) {
    await page.locator(selector).scrollIntoViewIfNeeded();
    await expect
      .poll(() =>
        page
          .locator(selector + " img")
          .evaluate((img) => (img as HTMLImageElement).naturalWidth),
      )
      .toBeGreaterThan(0);
  }
  const inputs = await page
    .getByRole("searchbox")
    .evaluateAll((items) => items.map((item) => item.id));
  expect(new Set(inputs).size).toBe(inputs.length);
});
test("mobile menu traps focus, closes with Escape and returns focus to the trigger", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const trigger = page.getByRole("button", { name: "Открыть меню" });
  await trigger.click();
  const dialog = page.getByRole("dialog", { name: "Навигация сайта" });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Shift+Tab");
  expect(
    await dialog.evaluate((element) =>
      element.contains(document.activeElement),
    ),
  ).toBe(true);
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  await expect(trigger).toBeFocused();
  await trigger.click();
  await dialog.getByRole("link", { name: "Каталог", exact: true }).click();
  await expect(page).toHaveURL(/\/catalog$/);
  await expect(dialog).not.toBeVisible();
});
test("active filter chips remove one condition and keep the rest", async ({
  page,
}) => {
  await page.goto(
    "/catalog?category=" +
      encodeURIComponent("Шкаф") +
      "&min_width_cm=120&max_width_cm=180&sort=price_asc",
  );
  await page.getByRole("link", { name: /Убрать фильтр: Ширина от/ }).click();
  await expect(page).not.toHaveURL(/min_width_cm/);
  await expect(page).toHaveURL(/max_width_cm=180/);
  await expect(page).toHaveURL(/sort=price_asc/);
  await expect(page.locator(".product-card")).toHaveCount(1);
});
test("mobile filter actions and photo preview fit the viewport", async ({
  page,
  request,
}, info) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto("/catalog");
  await page.getByRole("button", { name: "Фильтры", exact: true }).click();
  const drawer = page.getByRole("dialog", { name: "Фильтры каталога" });
  await drawer.locator(".dimension-details summary").click();
  await drawer.getByLabel("Ширина до").fill("180");
  await drawer
    .getByRole("button", { name: /Показать товары/ })
    .scrollIntoViewIfNeeded();
  await expect(
    drawer.getByRole("button", { name: /Показать товары/ }),
  ).toBeInViewport();
  await noOverflow(page);
  await page.screenshot({ path: info.outputPath("mobile-filters.png") });
  await page.getByRole("button", { name: "Закрыть фильтры" }).click();
  await page.goto("/catalog?mode=photo");
  const bytes = await (
    await request.get("http://127.0.0.1:8011/fixture-upload.jpg")
  ).body();
  await page.getByLabel("Выбрать фотографию мебели").setInputFiles({
    name: "furniture.jpg",
    mimeType: "image/jpeg",
    buffer: bytes,
  });
  await expect(
    page.getByRole("img", { name: "Выбранная фотография мебели" }),
  ).toBeVisible();
  await noOverflow(page);
  await page.screenshot({
    path: info.outputPath("mobile-photo.png"),
    fullPage: true,
  });
});
for (const width of [390, 1440]) {
  test(
    "consistent store screens at " + width + "px",
    async ({ page }, info) => {
      await page.setViewportSize({ width, height: 1000 });
      await page.addInitScript(() =>
        localStorage.setItem("mebel-mic:favorites:v1", '["00125"]'),
      );
      for (const [name, url] of [
        ["home", "/"],
        ["catalog", "/catalog"],
        ["product", "/catalog/00125"],
        ["favorites", "/favorites"],
      ]) {
        await page.goto(url);
        if (name === "home") {
          await page.locator(".showroom-image").scrollIntoViewIfNeeded();
          await page.locator(".selection-image").scrollIntoViewIfNeeded();
          await page.locator(".category-grid").scrollIntoViewIfNeeded();
          await page.evaluate(() => scrollTo(0, 0));
        } else if (name === "catalog" || name === "favorites")
          await expect(page.locator(".product-card").first()).toBeVisible();
        else {
          const image = page.locator(".gallery-main:visible img");
          await expect(image).toBeVisible();
          await expect
            .poll(() =>
              image.evaluate(
                (element) => (element as HTMLImageElement).naturalWidth,
              ),
            )
            .toBeGreaterThan(0);
        }
        await noOverflow(page);
        await page.screenshot({
          path: info.outputPath(name + "-" + width + ".png"),
          fullPage: true,
        });
      }
    },
  );
}

test("homepage keeps the approved 1024px composition", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 1024, height: 900 });
  await page.goto("/");
  const rect = async (selector: string) =>
    page.locator(selector).evaluate((element) => {
      const r = element.getBoundingClientRect();
      return { x: r.x, y: r.y, width: r.width, height: r.height };
    });
  for (const [selector, height] of [
    [".site-header", 93],
    [".hero", 277],
    [".hero-search", 90],
    [".selection-section", 142],
    [".showroom-section", 144],
  ] as const) {
    expect(
      Math.abs((await rect(selector)).height - height),
      selector,
    ).toBeLessThanOrEqual(2);
  }
  await expect(page.locator(".category-card")).toHaveCount(6);
  const rows = await page
    .locator(".category-card")
    .evaluateAll((cards) =>
      cards.map((card) => card.getBoundingClientRect().top),
    );
  expect(Math.max(...rows) - Math.min(...rows)).toBeLessThan(1);
  const photo = await rect(".section .product-visual >> nth=0");
  expect(photo.width / photo.height).toBeCloseTo(1.9, 1);
  const salonCopy = await rect(".showroom-copy"),
    salonPhoto = await rect(".showroom-image");
  expect(salonCopy.x).toBeLessThan(salonPhoto.x);
  const selection = await rect(".selection-section");
  expect(selection.height).toBeLessThan(150);
  await noOverflow(page);
  await page.locator(".showroom-image").scrollIntoViewIfNeeded();
  await page.locator(".category-grid").scrollIntoViewIfNeeded();
  await page.evaluate(() => scrollTo(0, 0));
  await page.screenshot({
    path: info.outputPath("home-reference-1024.png"),
    fullPage: true,
  });
});

test("header search keeps the unified backend ID search", async ({ page }) => {
  await page.goto("/");
  const form = page.getByRole("search", { name: "Поиск в шапке сайта" });
  await form.getByRole("searchbox").fill("MIC00265");
  await form.getByRole("button", { name: "Найти в каталоге" }).click();
  await expect(
    page.getByRole("main").getByRole("link", { name: "Невада", exact: true }),
  ).toBeVisible();
  await expect(page.locator(".product-card")).toHaveCount(1);
});
