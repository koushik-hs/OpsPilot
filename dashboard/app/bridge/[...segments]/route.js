const id = "[a-f0-9-]{36}";
const routes = {
  GET: new RegExp(`^(scenarios|incidents|incidents/${id}/events)$`),
  POST: new RegExp(`^(incidents|incidents/${id}/approvals/${id})$`),
};

async function forward(request, context) {
  const { segments } = await context.params;
  const path = segments.join("/");
  const source = request.headers.get("host") ?? "";
  if (!/^(localhost|127\.0\.0\.1)(:\d+)?$/.test(source)) {
    return Response.json({ detail: "Local dashboard only" }, { status: 403 });
  }
  if (!routes[request.method].test(path)) {
    return Response.json({ detail: "Unknown operator endpoint" }, { status: 404 });
  }
  const post = request.method === "POST";
  if (post && request.headers.get("origin") !== `http://${source}`) {
    return Response.json({ detail: "A same-origin dashboard request is required" }, { status: 403 });
  }
  const port = process.env.OPSPILOT_API_PORT ?? "8780";
  const token = process.env.OPSPILOT_API_TOKEN;
  if (!token || !/^\d{1,5}$/.test(port)) {
    return Response.json({ detail: "Local API settings are missing" }, { status: 503 });
  }
  try {
    const query = new URL(request.url).search;
    const upstream = await fetch(`http://127.0.0.1:${port}/${path}${query}`, {
      method: request.method,
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: post ? await request.text() : undefined,
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(8000),
    });
    return new Response(upstream.body, {
      status: upstream.status,
      headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
    });
  } catch {
    return Response.json({ detail: "The local agent API is unavailable" }, { status: 503 });
  }
}

export const GET = forward;
export const POST = forward;
