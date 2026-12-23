import { readFile } from "node:fs/promises";
import path from "node:path";

export const dynamic = "force-dynamic";

const assets = new Map([
  ["index.html", "text/html; charset=utf-8"],
  ["styles.css", "text/css; charset=utf-8"],
  ["app.js", "text/javascript; charset=utf-8"],
  ["runs.json", "application/json; charset=utf-8"],
  ["obsidian.webp", "image/webp"],
]);

export async function GET(_request, { params }) {
  const { asset = ["index.html"] } = await params;
  const [name] = asset;
  const type = assets.get(name);
  if (asset.length !== 1 || !type) return new Response("Not found", { status: 404 });

  const file = await readFile(path.join(process.cwd(), "..", "replay", name));
  // The same static page also runs directly from the replay directory.
  const body = name === "index.html"
    ? file.toString("utf8").replace("./styles.css", "/replay/styles.css").replace("./app.js", "/replay/app.js")
    : file;
  return new Response(body, { headers: { "Content-Type": type, "X-Content-Type-Options": "nosniff" } });
}
