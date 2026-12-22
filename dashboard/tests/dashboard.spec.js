const { expect, test } = require("@playwright/test");
const { execFileSync } = require("node:child_process");
const path = require("node:path");

test.afterEach(() => {
  const root = path.resolve(__dirname, "..", "..");
  const python = path.join(root, ".venv", ...(process.platform === "win32"
    ? ["Scripts", "python.exe"] : ["bin", "python"]));
  const options = {
    cwd: root,
    env: { ...process.env, COMPOSE_PROJECT_NAME: "opspilot-demo", OPSPILOT_PORT: process.env.OPSPILOT_PORT ?? "18080" },
    timeout: 65_000,
  };
  execFileSync(python, ["faults/run.py", "reset", "bad_proxy_config"], options);
  execFileSync(python, ["faults/check.py"], options);
});

test("the operator approves the exact rollback and sees health verification", async ({ page, request }) => {
  const blocked = await request.post("/bridge/incidents", {
    headers: { Origin: "https://other.example" },
    data: { scenario: "bad_proxy_config" },
  });
  expect(blocked.status()).toBe(403);

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Incident console" })).toBeVisible();
  await page.getByRole("article", { name: "Wrong proxy port" }).getByRole("button", { name: "Break it" }).click();
  const pending = page.getByRole("complementary", { name: "Pending approval" });
  await expect(pending.getByText("rollback_config")).toBeVisible({ timeout: 40_000 });
  await expect(pending.getByText("{}", { exact: true })).toBeVisible();
  await expect(page.getByText("Awaiting approval", { exact: true }).first()).toBeVisible();

  await pending.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByRole("status")).toHaveText("Resolved", { timeout: 40_000 });
  await expect(page.getByText("Health verified · HTTP 200")).toBeVisible();
  await expect(pending).toHaveCount(0);
});
