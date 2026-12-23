const { expect, test } = require("@playwright/test");

test("the console and mobile replay stay connected and fit the viewport", async ({ page, request }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByRole("link", { name: "Choose a scenario" }).click();
  await expect(page).toHaveURL(/#scenarios$/);
  await expect(page.getByRole("heading", { name: "Demo scenarios" })).toBeVisible();
  expect(await page.locator("body").evaluate((body) => body.scrollWidth)).toBeLessThanOrEqual(390);

  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name: "Replay" }).click();
  await expect(page.getByRole("heading", { name: "Incident replay" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Recorded incidents" }).getByRole("button")).toHaveCount(5);
  await page.getByRole("button", { name: "API requests a missing database" }).click();
  await expect(page.locator("#outcome")).toHaveText("Escalated");
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.locator("#position")).toHaveText(/^Step 2 of/);
  expect(await page.locator("body").evaluate((body) => body.scrollWidth)).toBeLessThanOrEqual(390);
  expect((await request.get("/replay/obsidian.webp")).headers()["content-type"]).toBe("image/webp");
  expect((await request.get("/replay/package-lock.json")).status()).toBe(404);

  await page.getByRole("link", { name: "Console" }).click();
  await expect(page.getByRole("heading", { name: "Incident console" })).toBeVisible();
});
