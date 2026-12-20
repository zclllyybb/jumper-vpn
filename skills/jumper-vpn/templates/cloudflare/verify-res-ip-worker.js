// Cloudflare Worker: jumper-res-check
// Route: https://check.<DOMAIN>/verify-res-ip
// Required Worker env var / secret: EXPECTED_RES_IP = "<YOUR_ZORO_RESIDENTIAL_IP>"
//
// Returns HTTP 204 (no-store) ONLY when the client egress IP matches the dedicated
// residential IPv4; returns HTTP 403 for any other IP (datacenter, direct ISP, etc.).

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/verify-res-ip") {
      return new Response("Not Found", {
        status: 404,
        headers: { "Cache-Control": "no-store" },
      });
    }

    const expectedIp = (env.EXPECTED_RES_IP || "").trim();
    const clientIp = (request.headers.get("CF-Connecting-IP") || "").trim();

    if (expectedIp && clientIp === expectedIp) {
      return new Response(null, {
        status: 204,
        headers: {
          "Cache-Control": "no-store",
          "X-Jumper-Verify": "residential-ok",
        },
      });
    }

    return new Response("Forbidden: non-residential egress IP", {
      status: 403,
      headers: {
        "Cache-Control": "no-store",
        "X-Jumper-Verify": "mismatch",
      },
    });
  },
};
