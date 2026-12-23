const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

const source = path.resolve(__dirname, "..", "..", "replay");
const assets = new Set(["index.html", "styles.css", "app.js", "runs.json", "obsidian.webp"]);

async function checkReplay() {
  const browser = await chromium.launch({ channel: process.env.OPSPILOT_BROWSER_CHANNEL, headless: true });
  try {
    const page = await browser.newPage();
    await page.route("**/*", (route) => {
      const url = new URL(route.request().url());
      const filename = url.pathname === "/" ? "index.html" : url.pathname.slice(1);
      if (url.hostname !== "replay.test" || !assets.has(filename)) return route.abort();
      return route.fulfill({ path: path.join(source, filename) });
    });
    await page.goto("http://replay.test/");
    await page.getByText("Scripted adapter with real Docker evidence", { exact: true }).waitFor();
    assert.equal(await page.getByRole("navigation").getByRole("button").count(), 5);
    assert.equal(await page.locator("#outcome").textContent(), "Resolved");

    await page.getByRole("button", { name: "Next", exact: true }).click();
    assert.match(await page.locator("#position").textContent(), /Step 2 of/);
    await page.getByRole("button", { name: "API requests a missing database", exact: true }).click();
    assert.equal(await page.locator("#outcome").textContent(), "Escalated");
    await page.getByRole("button", { name: "Play", exact: true }).click();
    await page.getByText(/^Step 2 of/).waitFor();
    await page.getByRole("button", { name: "Pause", exact: true }).click();
    console.log("PASS | static replay loads five runs, switches verdicts, steps, and plays with local assets");
  } finally {
    await browser.close();
  }
}

checkReplay().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
