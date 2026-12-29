import assert from "node:assert/strict";
import { test } from "node:test";
import { POST } from "../app/api/compras/explicacoes/route.js";
import { readPurchaseExplanations, savePurchaseExplanations } from "../lib/purchase-explanations-cache.mjs";

const origin = "http://127.0.0.1:3000";
const item = {
  origem: "calculo_cobertura", situacao: "risco_de_ruptura", saldo: 2, vendas_periodo: 15,
  dias_cobertura: 4, alvo: 9, entrada_elegivel: 1, quantidade_sugerida: 6, quantidade_atual: 6,
};

function request(items, headers = {}) {
  const body = JSON.stringify(items);
  return new Request(origin + "/api/compras/explicacoes", {
    method: "POST", body,
    headers: {
      host: "127.0.0.1:3000", origin, "sec-fetch-site": "same-origin",
      "content-type": "application/json", "content-length": String(Buffer.byteLength(body)),
      ...headers,
    },
  });
}

function configure(t, key = "example-fake-key") {
  for (const [name, value] of Object.entries({
    GEMINI_API_KEY: key, GEMINI_MODEL: "", NETLIFY: "false", PROCUREMENT_NETLIFY_BUILD: "false",
  })) {
    const initial = process.env[name];
    process.env[name] = value;
    t.after(() => {
      if (initial === undefined) delete process.env[name];
      else process.env[name] = initial;
    });
  }
}

function geminiResponse(items, finishReason = "STOP") {
  return Response.json({
    candidates: [{ finishReason, content: { parts: [{ text: JSON.stringify(items) }] } }],
  });
}

test("explica 50 sugestões em uma chamada e devolve textos na ordem original", async t => {
  configure(t);
  const rows = Array.from({ length: 50 }, (_, index) => ({
    ...item, quantidade_atual: index + 1, sku: "SKU_PRIVADO", descricao: "TEXTO_PRIVADO",
  }));
  const ordered = rows.map((_, index) => ({ index, texto: `Explicação ${index + 1}` }));
  const upstream = t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent");
    assert.equal(options.headers["x-goog-api-key"], "example-fake-key");
    assert.equal(options.redirect, "error");
    const call = JSON.parse(options.body);
    const evidence = JSON.parse(call.contents[0].parts[0].text);
    assert.equal(evidence.length, 50);
    assert.deepEqual(evidence[0], { ...item, quantidade_atual: 1, index: 0 });
    assert.doesNotMatch(options.body, /SKU_PRIVADO|TEXTO_PRIVADO|example-fake-key/);
    return geminiResponse(ordered.toReversed());
  });

  const response = await POST(request(rows));
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("cache-control"), "no-store");
  assert.deepEqual(await response.json(), { explicacoes: ordered.map(row => row.texto) });
  assert.equal(upstream.mock.callCount(), 1);
});

test("bloqueia origem remota e lotes ou dados inválidos antes de chamar o Gemini", async t => {
  configure(t);
  const upstream = t.mock.method(globalThis, "fetch", async () => assert.fail("Chamada inesperada"));
  assert.equal((await POST(request([item], { origin: "https://example.org" }))).status, 403);
  assert.equal((await POST(request([item], { "x-forwarded-for": "192.0.2.1" }))).status, 403);
  assert.equal((await POST(request([item], { "content-length": "25000" }))).status, 413);
  assert.equal((await POST(request(Array(51).fill(item)))).status, 400);
  assert.equal((await POST(request([{ ...item, saldo: "2" }]))).status, 400);
  assert.equal((await POST(request([{ ...item, quantidade_atual: 0 }]))).status, 400);
  assert.equal(upstream.mock.callCount(), 0);
});

test("trata chave ausente, limite do provedor e respostas incompletas", async t => {
  configure(t, "");
  const notConfigured = await POST(request([item]));
  assert.equal(notConfigured.status, 503);
  assert.match((await notConfigured.json()).detail, /GEMINI_API_KEY/);
  process.env.GEMINI_API_KEY = "example-fake-key";
  const providerResponses = [
    Response.json({ error: "example-fake-key" }, { status: 429 }),
    geminiResponse([{ index: 0, texto: "A" }, { index: 0, texto: "B" }]),
    geminiResponse([{ index: 0, texto: "A" }]),
    geminiResponse([{ index: 0, texto: "A" }, { index: 1, texto: "B" }], "MAX_TOKENS"),
  ];
  t.mock.method(globalThis, "fetch", async () => providerResponses.shift());
  for (const status of [429, 502, 502, 502]) {
    const response = await POST(request([item, item]));
    assert.equal(response.status, status);
    assert.doesNotMatch(await response.text(), /example-fake-key/);
  }
});

test("recupera explicações salvas somente para o ciclo e a revisão correspondentes", t => {
  const stored=new Map();
  const previous=Object.getOwnPropertyDescriptor(globalThis,"localStorage");
  Object.defineProperty(globalThis,"localStorage",{configurable:true,value:{
    getItem:key=>stored.get(key) ?? null,
    setItem:(key,value)=>stored.set(key,value),
  }});
  t.after(()=>{
    if(previous) Object.defineProperty(globalThis,"localStorage",previous);
    else delete globalThis.localStorage;
  });
  const revision=JSON.stringify([1,["A","B"],[item,item]]);
  const changed=JSON.stringify([1,["A","B"],[item,{...item,saldo:3}]]);
  const messages=["Reposição de A","Reposição de B"];
  assert.equal(readPurchaseExplanations("ciclo",revision,2),null);
  savePurchaseExplanations("ciclo",revision,messages);
  assert.deepEqual(readPurchaseExplanations("ciclo",revision,2),messages);
  assert.equal(readPurchaseExplanations("ciclo",changed,2),null);
  assert.equal(readPurchaseExplanations("outro",revision,2),null);
  assert.equal(readPurchaseExplanations("ciclo",revision,1),null);
  stored.set([...stored.keys()][0],"{arquivo incompleto");
  assert.equal(readPurchaseExplanations("ciclo",revision,2),null);
});
