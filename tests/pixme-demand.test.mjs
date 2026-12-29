import { test } from "node:test";
import assert from "node:assert/strict";
import { proxyPixmeDemand } from "../lib/pixme-demand.mjs";

const owner = "00000000-0000-0000-0000-000000000001";
const motos = "00000000-0000-0000-0000-000000000002";
const auto = "00000000-0000-0000-0000-000000000003";
const otherOwner = "00000000-0000-0000-0000-000000000004";

function request(path, options = {}) {
  return proxyPixmeDemand(new Request("https://vertice.test/api/pixme/demanda/"+path, {
    ...options, headers:{authorization:"Bearer session.test.token",...options.headers},
  }), path.split("?")[0].split("/"));
}

test("checks store ownership before forwarding and keeps both tokens scoped to their service", async t => {
  const env = {
    PIXME_SUPABASE_URL:"https://pixme-auth.test", PIXME_SUPABASE_PUBLIC_KEY:"public-test",
    PIXME_PROCUREMENT_STORES:JSON.stringify({
      "rr-motos":{pixmeStoreId:motos,ownerId:owner},"rr-autopecas":{pixmeStoreId:auto,ownerId:otherOwner},
    }),
    PROCUREMENT_API_URL:"https://fastapi.test", PROCUREMENT_DEMAND_SERVICE_TOKEN:"server-test",
  };
  const previous = Object.fromEntries(Object.keys(env).map(name=>[name,process.env[name]]));
  Object.assign(process.env,env);
  t.after(()=>{
    for (const [name,value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  });
  let calls = 0;
  let linked = true;
  let upstreamDenial;
  t.mock.method(globalThis,"fetch",async (url,options)=>{
    const target = new URL(url);
    if (target.origin === env.PIXME_SUPABASE_URL) {
      assert.equal(options.headers.authorization,"Bearer session.test.token");
      assert.equal(options.headers.apikey,env.PIXME_SUPABASE_PUBLIC_KEY);
      if (target.pathname === "/auth/v1/user") return Response.json({id:owner});
      assert.equal(target.pathname,"/rest/v1/stores");
      assert.equal(target.searchParams.get("owner_id"),"eq."+owner);
      return Response.json(linked && target.searchParams.get("id").includes(motos) ? [{id:motos}] : []);
    }
    assert.equal(target.origin,env.PROCUREMENT_API_URL);
    assert.equal(options.headers.authorization,"Bearer server-test");
    assert.equal(options.headers["x-procurement-store"],"rr-motos");
    assert.equal(options.headers["x-procurement-actor"],"Pixme "+owner);
    calls++;
    if (upstreamDenial) return upstreamDenial;
    if (target.pathname === "/api/compras/v1/cotacoes/comparar") {
      assert.equal(options.method,"POST");
      assert.equal(target.search,"?loja_id=rr-motos");
      assert.equal(options.headers["idempotency-key"],undefined);
      const form = await new Response(options.body,{headers:options.headers}).formData();
      assert.deepEqual(form.getAll("fornecedores"),["A","B"]);
      assert.deepEqual(form.getAll("cotacoes").map(file=>file.name),["a.csv","b.csv"]);
      assert.equal(await form.get("cotacoes").text(),"peça;preço");
      return Response.json({fornecedores:[]});
    }
    if (options.method === "POST") {
      const adaptive = options.headers["idempotency-key"] === "adaptive-key";
      if (!adaptive) assert.equal(options.headers["idempotency-key"],"example-key");
      assert.deepEqual(JSON.parse(options.body),{loja_id:"rr-motos",modo:"erp_automatico",autor:"Pixme "+owner,
        ...(adaptive ? {janela_dias:365} : {})});
      return Response.json({status:"pendente",id:"a".repeat(32)},{status:202});
    }
    assert.equal(target.searchParams.get("loja_id"),"rr-motos");
    return Response.json({status:"concluida",resultado:{}});
  });

  assert.deepEqual(await (await request("pixme/lojas")).json(),{lojas:["rr-motos"]});
  assert.equal((await request("ciclos/analises/atual?loja_id=rr-autopecas")).status,403);
  assert.equal((await request("vendas?loja_id=rr-autopecas")).status,403);
  assert.equal((await request("estoque?loja_id=rr-motos",{headers:{authorization:"invalid"}})).status,401);
  assert.equal((await request("ciclos")).status,404);
  assert.equal(calls,0);
  assert.equal((await request("estoque?loja_id=rr-motos")).status,200);
  assert.equal((await request("vendas?loja_id=rr-motos&mes=2026-12")).status,200);
  const body = JSON.stringify({loja_id:"rr-motos",modo:"erp_automatico",autor:"Fake",linhas:[{}]});
  assert.equal((await request("ciclos/analisar",{method:"POST",body:JSON.stringify({...JSON.parse(body),janela_dias:365}),
    headers:{"content-type":"application/json","idempotency-key":"adaptive-key"}})).status,202);
  assert.equal((await request("ciclos/analisar",{method:"POST",body,headers:{
    "content-type":"application/json","content-length":String(body.length),"idempotency-key":"example-key",
  }})).status,202);
  assert.equal((await request("ciclos/analises/"+"a".repeat(32)+"?loja_id=rr-motos")).status,200);
  assert.equal((await request("ciclos/analises/atual?loja_id=rr-motos")).status,200);
  upstreamDenial = new Response("<html>Forbidden</html>",{status:403});
  const denied = await request("estoque?loja_id=rr-motos");
  assert.equal(denied.status,403);
  assert.equal(denied.headers.get("cache-control"),"private, no-store");
  assert.deepEqual(await denied.json(),{detail:"A API do Vértice recusou a operação."});
  upstreamDenial = new Response(new ReadableStream({
    cancel() { throw new Error("Upstream closed the stream"); },
  }),{status:401});
  assert.equal((await request("estoque?loja_id=rr-motos")).status,401);
  upstreamDenial = undefined;
  const quotes = new FormData();
  for (const name of ["A","B"]) {
    quotes.append("fornecedores",name);
    quotes.append("cotacoes",new Blob(["peça;preço"]),name.toLowerCase()+".csv");
  }
  const compare = "cotacoes/comparar?loja_id=rr-motos";
  const upload = {method:"POST",body:quotes};
  assert.equal((await request(compare)).status,404);
  assert.equal((await request(compare+"&loja_id=rr-autopecas",upload)).status,400);
  assert.equal((await request("cotacoes/comparar?loja_id=rr-autopecas",upload)).status,403);
  assert.equal((await request(compare,{method:"POST",body:"{}"})).status,415);
  assert.equal((await request(compare,{...upload,headers:{"content-length":"1"}})).status,400);
  const limit = 4*1024*1024;
  const declared = await request(compare,{...upload,headers:{"content-length":String(limit+1)}});
  assert.equal(declared.status,413);
  assert.match((await declared.json()).detail,/4 MiB/);
  const large = new FormData();
  large.append("fornecedores","A");
  large.append("cotacoes",new Blob(["peça;preço"]),"a.csv");
  large.append("fornecedores","B");
  const appendFile = bytes => large.append("cotacoes",new Blob([new Uint8Array(bytes)]),"b.csv");
  appendFile(0);
  const overhead = (await new Response(large).arrayBuffer()).byteLength;
  for (const excess of [1,0]) {
    large.delete("cotacoes");
    large.append("cotacoes",new Blob(["peça;preço"]),"a.csv");
    appendFile(limit-overhead+excess);
    const response = await request(compare,{method:"POST",body:large});
    assert.equal(response.status,excess ? 413 : 200);
    if (excess) assert.match((await response.json()).detail,/4 MiB/);
  }
  assert.equal((await request(compare+"&autor=falso",{...upload,headers:{
    "x-procurement-store":"rr-autopecas", "x-procurement-actor":"falso",
  }})).status,200);
  linked = false;
  assert.equal((await request(compare,upload)).status,403);
  assert.equal((await request("ciclos/analises/atual?loja_id=rr-motos")).status,403);
  assert.equal((await request("ciclos/analises/"+"a".repeat(32)+"?loja_id=rr-motos")).status,403);
  assert.equal(calls,10);
});
