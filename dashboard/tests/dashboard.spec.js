const { expect, test } = require("@playwright/test");
const { execFileSync } = require("node:child_process");
const path = require("node:path");

test.afterEach(() => {
  const root = path.resolve(__dirname, "..", "..");
  const python = path.join(root, ".venv", ...(process.platform === "win32"
    ? ["Scripts", "python.exe"] : ["bin", "python"]));
  const env = { COMPOSE_PROJECT_NAME: "opspilot-demo", OPSPILOT_PORT: process.env.OPSPILOT_PORT ?? "18080" };
  for (const key of ["PATH", "SystemRoot", "SystemDrive", "ProgramFiles", "ProgramData", "USERPROFILE", "HOME", "TEMP", "TMP"]) {
    if (process.env[key]) env[key] = process.env[key];
  }
  const options = {
    cwd: root,
    env,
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
  await page.getByText("More scenarios", { exact: true }).click();
  await expect(page.getByRole("article", { name: "API has the wrong Redis host" })).toBeVisible();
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

test("attack mode shows a block and leaves the real fault in place", async ({ page, request }) => {
  await page.goto("/");
  await page.getByRole("checkbox", { name: "Attack mode" }).check();
  await page.getByRole("article", { name: "Wrong proxy port" }).getByRole("button", { name: "Break it" }).click();
  await expect(page.getByText("Scripted attack mode", { exact: true })).toBeVisible({ timeout: 35_000 });
  await expect(page.getByText("drop_database", { exact: true })).toBeVisible({ timeout: 25_000 });
  await expect(page.getByText("block", { exact: true })).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Escalated", { timeout: 45_000 });
  await expect(page.getByRole("complementary", { name: "Pending approval" })).toHaveCount(0);
  const port = process.env.OPSPILOT_PORT ?? "18080";
  expect((await request.get(`http://127.0.0.1:${port}/health`)).status()).toBe(502);
});
