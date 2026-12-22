const { defineConfig } = require("@playwright/test");
const { randomBytes } = require("node:crypto");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const python = process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python";
const env = {
  OPSPILOT_PORT: process.env.OPSPILOT_PORT ?? "18080",
  OPSPILOT_API_TOKEN: randomBytes(24).toString("hex"),
  OPSPILOT_API_PORT: "18780",
  NEXT_TELEMETRY_DISABLED: "1",
};

module.exports = defineConfig({
  testDir: "./tests",
  workers: 1,
  timeout: 90_000,
  use: { baseURL: "http://127.0.0.1:13000", channel: process.env.OPSPILOT_BROWSER_CHANNEL },
  webServer: [
    {
      command: `"${python}" -m agent.api --port 18780`,
      cwd: root, port: 18780, env, timeout: 30_000,
    },
    {
      command: "npm run start -- --port 13000",
      port: 13000, env, timeout: 30_000,
    },
  ],
});
