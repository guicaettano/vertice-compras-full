function pixmeOrigin(value) {
  if (!value) return null;
  const url = new URL(value);
  if (url.protocol !== "https:" || value !== url.origin || url.hostname.includes("*")) {
    throw new Error("PIXME_FRAME_ORIGIN deve ser uma origem HTTPS exata, sem caminho.");
  }
  return url.origin;
}

const netlify = process.env.NETLIFY === "true";
const frameOrigin = pixmeOrigin(process.env.PIXME_FRAME_ORIGIN ||
  (netlify ? "https://usepixme.netlify.app" : ""));
const nextConfig = {
  devIndicators: false,
  agentRules: false,
  env: {
    NEXT_PUBLIC_PIXME_FRAME_ORIGIN: frameOrigin ?? "",
    PROCUREMENT_NETLIFY_BUILD: netlify ? "true" : "false",
  },
  async headers() {
    if (!frameOrigin) return [];
    const excludedModes = ["legado", "agentes", "ciclo"];
    const policy = (ancestors) => [{ key: "Content-Security-Policy", value: "frame-ancestors " + ancestors }];
    const defaultHeaders = policy("'self'");
    if (netlify) {
      // The same prerendered page can have a different frame policy for each query.
      defaultHeaders.push({ key: "Netlify-Vary", value: "query=" + ["aba", ...excludedModes].join("|") });
    }
    return [
      { source: "/compras", headers: defaultHeaders },
      {
        source: "/compras",
        has: [{ type: "query", key: "aba", value: "vendas" }],
        missing: excludedModes.map(key => ({ type: "query", key })),
        headers: policy(frameOrigin),
      },
    ];
  },
  async redirects() {
    return ["/", "/painel", "/agente"].map(source => ({
      source, destination: "/compras", permanent: false,
    }));
  },
  outputFileTracingExcludes: {
    "/*": ["./.venv/**", "./.sessao-loja/**", "./.cotacoes/**"],
  },
};

export default nextConfig;
