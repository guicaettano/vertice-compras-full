import { test } from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { Readable } from "node:stream";
import { proxyPurchase } from "../lib/purchase-bridge.mjs";

const host = "127.0.0.1:3000";
const id = "a".repeat(32);
const base = "http://"+host+"/api/compras/v1/";
test("the hosted standalone API never asks for a Pixme session", async () => {
  const previous = process.env.PROCUREMENT_NETLIFY_BUILD;
  process.env.PROCUREMENT_NETLIFY_BUILD = "true";
  try {
    const response = await run("GET","estoque?loja_id=rr-motos");
    assert.equal(response.status,503);
    assert.match((await response.json()).detail,/acesso direto/);
  } finally {
    if (previous === undefined) delete process.env.PROCUREMENT_NETLIFY_BUILD;
    else process.env.PROCUREMENT_NETLIFY_BUILD = previous;
  }
});

function run(method,path,headers={},body) {
  return proxyPurchase(new Request(base+path,{
    method, body, headers:{host,origin:"http://"+host,"sec-fetch-site":"same-origin",
      "content-type":"application/json","content-length":String(Buffer.byteLength(body || "")), ...headers},
  }),path.split("?")[0].split("/"));
}

test("relays demand analysis over local HTTP and preserves ERP errors", async t => {
  const body = JSON.stringify({loja_id:"rr-autopecas"});
  const detailing = {detail:"Credencial TagPlus expirada."};
  const upstream = t.mock.method(http, "request", (url, options, callback) => {
    assert.equal(url, "http://127.0.0.1:8000/api/compras/v1/ciclos/analisar");
    assert.equal(options.method, "POST");
    assert.deepEqual(options.headers, {
      "content-type":"application/json", "content-length": Buffer.byteLength(body), "idempotency-key":"test-analysis",
    });
    return {once() {}, end(payload) {
      assert.equal(payload.toString(), body);
      const response = Readable.from([JSON.stringify(detailing)]);
      response.statusCode = 503;
      callback(response);
    }};
  });
  const result = await run("POST", "ciclos/analisar", {"idempotency-key":"test-analysis"}, body);
  assert.equal(result.status, 503);
  assert.deepEqual(await result.json(), detailing);
  assert.equal(upstream.mock.callCount(), 1);
});

test("rejects cross-site, forwarded, arbitrary routes and unsupported actions",async()=>{
  for (const headers of [{host:"example.org"},{origin:"http://localhost:3000"},{"x-forwarded-for":"192.0.2.1"},
    {"sec-fetch-site":"cross-site"},{"via":"gateway"},{"x-forwarded-host":"remote"}]) {
    assert.equal((await run("GET","ciclos",headers)).status,403);
  }
  for(const path of ["ciclos/"+id+"/eventos","reposicoes","sincronizacoes","execucoes?loja=invalida",
    "ciclos/../reposicoes","propostas/"+id+"/arquivos/../interno"]) {
    assert.equal((await run("GET",path)).status,404);
  }
  assert.equal((await run("POST","reposicoes/"+id+"/eventos",{},'{"tipo":"confirmar_pedidos"}')).status,403);
  assert.equal((await run("POST","ciclos",{},"{}")).status,400);
  assert.equal((await run("POST","ciclos",{"content-length":"50000000"},"{}")).status,413);
  assert.equal((await run("POST","ciclos",{"content-length":"1"},"{}")).status,413);
});

test("limits destination, query and relayed headers",async t=>{
  const mock=t.mock.method(globalThis,"fetch",async()=>Response.json({id},{status:201}));
  const key="unique-test-key";
  const response=await run("POST","ciclos",{"idempotency-key":key,cookie:"ignore","x-forwarded-for":"127.0.0.1"},"{}");
  assert.equal(response.status,201);
  assert.deepEqual(await response.json(),{id});
  const [url,request]=mock.mock.calls[0].arguments;
  assert.equal(url,"http://127.0.0.1:8000/api/compras/v1/ciclos");
  assert.deepEqual(Object.fromEntries(request.headers),{"content-type":"application/json","idempotency-key":key});
  assert.equal(request.redirect,"error");
  await run("GET","execucoes?loja=rr-motos&extra=not-allowed");
  assert.equal(mock.mock.calls[1].arguments[0],"http://127.0.0.1:8000/api/compras/v1/execucoes?loja=rr-motos");
  await run("PATCH","ciclos/"+id+"/linhas/0001",{},"{}");
  assert.equal(mock.mock.calls[2].arguments[0],"http://127.0.0.1:8000/api/compras/v1/ciclos/"+id+"/linhas/0001");
});

test("preserves binary exports and blocks caching",async t=>{
  t.mock.method(globalThis,"fetch",async()=>new Response(new Uint8Array([1,2,255]),{
    headers:{"content-disposition":"attachment; filename=orders.xlsx","set-cookie":"ignore"},
  }));
  const response=await run("GET","propostas/"+id+"/arquivos/11222333000181");
  assert.match(response.headers.get("cache-control"),/no-store/);
  assert.equal(response.headers.get("set-cookie"),null);
  assert.deepEqual([...new Uint8Array(await response.arrayBuffer())],[1,2,255]);
});

test("forwards the purchase order PDF through the local cycle export",async t=>{
  const mock=t.mock.method(globalThis,"fetch",async()=>new Response("%PDF-1.4",{
    headers:{"content-type":"application/pdf","content-disposition":"attachment; filename=pedido.pdf"},
  }));
  const response=await run("GET","ciclos/"+id+"/arquivos/pedido");
  assert.equal(mock.mock.calls[0].arguments[0],"http://127.0.0.1:8000/api/compras/v1/ciclos/"+id+"/arquivos/pedido");
  assert.equal(response.headers.get("content-type"),"application/pdf");
  assert.equal(response.headers.get("content-disposition"),"attachment; filename=pedido.pdf");
  assert.equal(await response.text(),"%PDF-1.4");
});

test("relays only allowed sales query values through the local bridge",async t=>{
  const mock=t.mock.method(globalThis,"fetch",async()=>Response.json({itens:[]}));
  const valid=await run("GET","vendas?loja_id=rr-autopecas&mes=2026-12&pagina=12&extra=ignore");
  assert.equal(valid.status,200);
  assert.equal(mock.mock.calls[0].arguments[0],
    "http://127.0.0.1:8000/api/compras/v1/vendas?loja_id=rr-autopecas&mes=2026-12&pagina=12");
  const grouped=await run("GET","vendas?loja_id=rr-motos&mes=2026-12&visao=vendas");
  assert.equal(grouped.status,200);
  assert.equal(mock.mock.calls[1].arguments[0],
    "http://127.0.0.1:8000/api/compras/v1/vendas?loja_id=rr-motos&mes=2026-12&pagina=1&visao=vendas");
  for (const query of ["loja_id=outra&mes=2026-12","loja_id=rr-motos&mes=2026-13","loja_id=rr-motos&mes=2026-12&pagina=0"]) {
    assert.equal((await run("GET","vendas?"+query)).status,404);
  }
  assert.equal((await run("POST","vendas",{},"{}")).status,404);
  assert.equal((await run("GET","vendas?loja_id=rr-motos&mes=2026-12&visao=outro")).status,404);
  assert.equal(mock.mock.calls.length,2);
});

test("relays only local, read-only stock requests with a valid store and page",async t=>{
  const upstream=t.mock.method(globalThis,"fetch",async()=>Response.json({itens:[]}));
  const valid=await run("GET","estoque?loja_id=rr-autopecas&pagina=12&extra=ignore");
  assert.equal(valid.status,200);
  assert.equal(upstream.mock.calls[0].arguments[0],
    "http://127.0.0.1:8000/api/compras/v1/estoque?loja_id=rr-autopecas&pagina=12");
  assert.equal((await run("GET","estoque?loja_id=rr-motos",{"sec-fetch-site":"cross-site"})).status,403);
  for (const query of ["loja_id=outra", "loja_id=rr-motos&pagina=0", "loja_id=rr-motos&pagina=1001"]) {
    assert.equal((await run("GET","estoque?"+query)).status,404);
  }
  assert.equal((await run("POST","estoque?loja_id=rr-motos",{},"{}")).status,404);
  assert.equal(upstream.mock.calls.length,1);
});

test("routes MVP imports and downloads through the same restricted bridge",async t=>{
  const mock=t.mock.method(globalThis,"fetch",async(_url,request)=>request.method==="GET"
    ? new Response("xlsx",{headers:{"content-disposition":"attachment; filename=lista.xlsx"}})
    : Response.json({id}));
  assert.equal((await run("POST","ciclos/analisar",{},"{}")).status,400);
  assert.equal((await run("POST","ciclos/importar",{"idempotency-key":"list-test-key"},"{}")).status,415);
  const boundary="test-boundary";
  const archive=`--${boundary}\r\nContent-Disposition: form-data; name="arquivo"; filename="lista.csv"\r\n\r\nsku\r\n0001\r\n--${boundary}--\r\n`;
  const imported=await run("POST","ciclos/importar",{
    "content-type":`multipart/form-data; boundary=${boundary}`,"idempotency-key":"list-test-key",
  },archive);
  assert.equal(imported.status,200);
  assert.match(mock.mock.calls[0].arguments[0],/\/ciclos\/importar$/);
  assert.equal(await mock.mock.calls[0].arguments[1].body.text(),archive);
  const sheet=await run("GET",`ciclos/${id}/arquivos/modelo`);
  assert.equal(await sheet.text(),"xlsx");
  assert.equal((await run("GET",`ciclos/${id}/arquivos/segredos`)).status,404);
});

test("looks up the demand policy for the selected store", async t => {
  const policy = { politica: { versao: 2, parametros: { janela_vendas_dias: 60 } } };
  const upstream = t.mock.method(globalThis, "fetch", async () => Response.json(policy));
  const response = await run("GET", "configuracoes?loja_id=rr-motos&unsafe=ignore");
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), policy);
  assert.equal(upstream.mock.calls[0].arguments[0],
    "http://127.0.0.1:8000/api/compras/v1/configuracoes?loja_id=rr-motos");
});

test("loads the active purchase list for an allowed store", async t => {
  const upstream = t.mock.method(globalThis, "fetch", async () => Response.json(null));
  const response = await run("GET", "ciclos/lista-ativa?loja_id=rr-autopecas&unsafe=ignore");
  assert.equal(response.status, 200);
  assert.equal(await response.json(), null);
  assert.equal(upstream.mock.calls[0].arguments[0],
    "http://127.0.0.1:8000/api/compras/v1/ciclos/lista-ativa?loja_id=rr-autopecas");
  assert.equal((await run("GET", "ciclos/lista-ativa?loja_id=outra")).status, 404);
});
