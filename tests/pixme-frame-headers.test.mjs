import assert from "node:assert/strict";
import { test } from "node:test";

test("Netlify varies the purchase page cache on every parameter that changes its frame policy", async t => {
  const names = ["NETLIFY", "PIXME_FRAME_ORIGIN"];
  const previous = Object.fromEntries(names.map(name => [name, process.env[name]]));
  t.after(() => {
    for (const [name, value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  });
  process.env.NETLIFY = "true";
  delete process.env.PIXME_FRAME_ORIGIN;

  const { default: config } = await import("../next.config.mjs");
  const [defaultRule, salesRule] = await config.headers();

  assert.equal(defaultRule.source, "/compras");
  assert.equal(defaultRule.has, undefined);
  assert.equal(defaultRule.missing, undefined);
  assert.deepEqual(defaultRule.headers, [
    { key: "Content-Security-Policy", value: "frame-ancestors 'self'" },
    { key: "Netlify-Vary", value: "query=aba|legado|agentes|ciclo" },
  ]);
  assert.deepEqual(salesRule, {
    source: "/compras",
    has: [{ type: "query", key: "aba", value: "vendas" }],
    missing: ["legado", "agentes", "ciclo"].map(key => ({ type: "query", key })),
    headers: [{ key: "Content-Security-Policy", value: "frame-ancestors https://usepixme.netlify.app" }],
  });
});
