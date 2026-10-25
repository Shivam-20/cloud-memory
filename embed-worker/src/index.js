/** Workers AI embedding proxy for the memory app. Mimics the CF REST body. */

/** Constant-time Bearer check (timingSafeEqual throws on length mismatch). */
function bearerOk(received, expected) {
  const enc = new TextEncoder();
  const a = enc.encode(received);
  const b = enc.encode(expected);
  return a.length === b.length && crypto.subtle.timingSafeEqual(a, b);
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204 });
    }
    if (request.method !== "POST") {
      return Response.json(
        { success: false, errors: [{ message: "POST required" }] },
        { status: 405 },
      );
    }
    const want = env.EMBED_TOKEN || "";
    const got = request.headers.get("Authorization") || "";
    if (!want || !bearerOk(got, `Bearer ${want}`)) {
      return Response.json(
        {
          success: false,
          errors: [{ code: 10000, message: "Authentication error" }],
        },
        { status: 401 },
      );
    }
    let payload = {};
    try {
      payload = await request.json();
    } catch {
      payload = {};
    }
    const texts = payload.text ?? payload.texts;
    if (!texts) {
      return Response.json(
        { success: false, errors: [{ message: "missing text" }] },
        { status: 400 },
      );
    }
    const result = await env.AI.run("@cf/baai/bge-base-en-v1.5", { text: texts });
    return Response.json({ success: true, result });
  },
};
