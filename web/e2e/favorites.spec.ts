import { test, expect } from "@playwright/test";

test("favorite button does not navigate and survives reload", async ({
  page,
}) => {
  await page.goto("/catalog/00125");
  await page.getByRole("button", { name: /Добавить в избранное/ }).click();
  await expect(page).toHaveURL(/\/catalog\/00125$/);
  await page.reload();
  await expect(
    page.getByRole("button", { name: /Убрать из избранного/ }),
  ).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("link", { name: "Избранное: 1" }).click();
  await expect(
    page.getByRole("link", { name: "Анна", exact: true }),
  ).toBeVisible();
  expect(
    await page.evaluate(() =>
      JSON.parse(localStorage.getItem("mebel-mic:favorites:v1")!),
    ),
  ).toEqual(["00125"]);
});

test("missing favorites are removed after a successful ID response", async ({
  page,
}) => {
  await page.addInitScript(() =>
    localStorage.setItem("mebel-mic:favorites:v1", '["00125","MIC99999"]'),
  );
  await page.goto("/favorites");
  await expect(
    page.getByRole("link", { name: "Анна", exact: true }),
  ).toBeVisible();
  await expect
    .poll(() =>
      page.evaluate(() => localStorage.getItem("mebel-mic:favorites:v1")),
    )
    .toBe('["00125"]');
});
