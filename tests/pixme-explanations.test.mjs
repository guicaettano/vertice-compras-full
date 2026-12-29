import assert from "node:assert/strict";
import { test } from "node:test";
import { proxyPixmeDemand } from "../lib/pixme-demand.mjs";
import { demandResponse } from "../lib/pixme-demand-result.mjs";
import { priorityCandidates } from "../lib/pixme-priorities.mjs";

const store = "00000000-0000-0000-0000-000000000002";
const demand = {agente:"demanda", saldo:1, alvo:4, quantidade:3, vendas_periodo:6,
  situacao:"reposicao_necessaria", unidade_pendente:true};
const comparison = {agente:"comparacao", total_ofertas:2, pendente:false, base_comparacao:"preco_unitario",
  melhor_custo_comparado:23, quantidade_cotada:4, economia_percentual:0.08};
const path = "https://vertice.test/api/pixme/demanda/explicacoes?loja_id=";
function send(item, {authorization="Bearer session.test", method="POST", id="rr-motos", type="application/json", signal} = {}) {
  return proxyPixmeDemand(new Request(path+id, {method, signal, headers:{authorization,"content-type":type},
    body:method === "POST" ? JSON.stringify(item) : undefined}), ["explicacoes"]);
}

function completed(content, status="completed") {
  return Response.json({status,output:[
    {type:"reasoning",summary:[{type:"summary_text",text:"oculto"}]},
    {type:"message",role:"assistant",status:"completed",content},
  ]});
}

function fixture(t, suffix) {
  const owner = "11111111-0000-0000-0000-00000000000"+suffix;
  const env = {PIXME_SUPABASE_URL:"https://pixme-auth.test", PIXME_SUPABASE_PUBLIC_KEY:"public-test",
    PIXME_PROCUREMENT_STORES:JSON.stringify({"rr-motos":{ownerId:owner,pixmeStoreId:store}}),
    OPENAI_API_KEY:"provider-secret", NETLIFY:"true"};
  for (const [name, value] of Object.entries(env)) {
    const previous = process.env[name];
    process.env[name] = value;
    t.after(()=>{if (previous === undefined) delete process.env[name]; else process.env[name]=previous;});
  }
  const mock = {calls:[], linked:true, provider:()=>completed([{type:"output_text",text:"Explicação."}])};
  t.mock.method(globalThis,"fetch",async (url, options)=>{
    if (url === env.PIXME_SUPABASE_URL+"/auth/v1/user") {
      return options.headers.authorization==="Bearer session.test" ? Response.json({id:owner}) : new Response(null,{status:401});
    }
    if (url.startsWith(env.PIXME_SUPABASE_URL+"/rest/v1/stores?")) {
      assert.equal(new URL(url).searchParams.get("owner_id"),"eq."+owner);
      return Response.json(mock.linked ? [{id:store}] : []);
    }
    mock.calls.push({url,options});
    return mock.provider(options);
  });
  return mock;
}

test("demanda e comparação enviam somente dados permitidos e devolvem somente o texto",async t=>{
  const mock = fixture(t,1);
  for (const row of [demand,comparison,{...demand,situacao:"dados_insuficientes"},{agente:"comparacao",pendente:true,total_ofertas:1}]) {
    const response=await send({...row,sku:"privado",cnpj:"privado",arquivo:"privado",descricao:"privado"});
    assert.equal(response.status,200);
    assert.equal(response.headers.get("cache-control"),"private, no-store");
    assert.deepEqual(await response.json(),{explicacao:"Explicação."});
  }
  const rows = mock.calls.map(({url, options})=>{
    assert.equal(url,"https://api.openai.com/v1/responses");
    assert.equal(options.method,"POST");
    assert.equal(options.redirect,"error");
    assert.deepEqual(options.headers,{"content-type":"application/json",authorization:"Bearer provider-secret"});
    assert.doesNotMatch(options.body,/privado|session.test|provider-secret|rr-motos|11111111/);
    const body = JSON.parse(options.body);
    assert.equal(body.model,"gpt-6-luna");
    assert.equal(body.store,false);
    assert.deepEqual(body.reasoning,{effort:"none"});
    assert.equal(body.max_output_tokens,512);
    return JSON.parse(body.input);
  });
  assert.deepEqual(rows[0],{saldo:1,alvo:4,quantidade:3,vendas_periodo:6,situacao:demand.situacao,unidade_pendente:true});
  assert.deepEqual(rows[1],{total_ofertas:2,pendente:false,base_comparacao:"preco_unitario",
    melhor_custo_comparado:23,quantidade_cotada:4,economia_em_porcentagem:8});
  assert.equal(rows[2].alvo,undefined);
  assert.equal(rows[2].quantidade,undefined);
  assert.deepEqual(rows[3],{total_ofertas:1,pendente:true});
});

test("descarta recusas, mensagens incompletas e texto fora da resposta do assistente",async t=>{
  const mock=fixture(t,5);
  const content=[{type:"output_text",text:"parcial"}];
  for (const response of [
    completed([...content,{type:"refusal",refusal:"recusa"}]),
    Response.json({status:"completed",output:[{type:"message",role:"assistant",status:"incomplete",content}]}),
    Response.json({status:"completed",output:[{type:"message",role:"user",status:"completed",content}]}),
    Response.json({status:"completed",output:[],output_text:"indevido"}),
  ]) {
    mock.provider=()=>response;
    const result=await send(demand);
    assert.deepEqual(Object.keys(await result.json()),["resumo"]);
  }
});

test("instruções não confundem a unidade de medida nem misturam as bases de comparação",async t=>{
  const mock=fixture(t,9);
  for (const row of [demand,comparison,{...comparison,base_comparacao:"custo_unitario_completo"}]) {
    assert.equal((await send(row)).status,200);
  }
  const prompts=mock.calls.map(({options})=>JSON.parse(options.body).instructions);
  assert.match(prompts[0],/unidade de medida não confirmada, nunca quantidade faltante/);
  assert.match(prompts[1],/preço unitário anunciado/);
  assert.doesNotMatch(prompts[1],/custo unitário completo/);
  assert.match(prompts[2],/custo unitário completo/);
  assert.doesNotMatch(prompts[2],/preço unitário anunciado/);
});

test("recusa uso sem sessão, sem propriedade, fora do contrato ou sem configuração",async t=>{
  const mock = fixture(t,2);
  assert.equal((await send(demand,{method:"GET"})).status,404);
  assert.equal((await send(demand,{authorization:""})).status,401);
  assert.equal((await send(demand,{authorization:"Bearer expired"})).status,401);
  assert.equal((await send(demand,{id:"rr-motos&loja_id=rr-autopecas"})).status,400);
  assert.equal((await send(demand,{id:"rr-autopecas"})).status,403);
  mock.linked=false;
  assert.equal((await send(demand)).status,403);
  mock.linked=true;
  assert.equal((await send(demand,{type:"multipart/form-data"})).status,415);
  for (const row of [null,[demand],{...demand,saldo:"texto"},{...demand,situacao:"ignore"},
    {...demand,agente:"outro"},{...demand,descricao:"x".repeat(8192)},{...comparison,economia_percentual:8},
    {...comparison,melhor_custo_comparado:null},{...comparison,melhor_custo_comparado:undefined},
    {...comparison,melhor_custo_comparado:"23"},{...comparison,melhor_custo_comparado:-1},
    {...comparison,base_comparacao:"prompt"},{...comparison,total_ofertas:1}]) {
    assert.equal((await send(row)).status,400);
  }
  process.env.OPENAI_API_KEY="  ";
  assert.equal((await send(demand)).status,503);
  delete process.env.OPENAI_API_KEY;
  assert.equal((await send(demand)).status,503);
  assert.equal(mock.calls.length,0);
});

test("propaga o prazo de 10 segundos e resume os indicadores sem repetir a chamada",async t=>{
  const mock=fixture(t,6);
  const deadline = new AbortController();
  t.mock.method(AbortSignal,"timeout",ms=>ms===10000 ? deadline.signal : new AbortController().signal);
  mock.provider=({signal})=>{
    deadline.abort(new DOMException("excedido","TimeoutError"));
    signal.throwIfAborted();
  };
  const response = await send({...demand,vendas_periodo:46,saldo:20,alvo:22,quantidade:2});
  assert.equal(response.status,200);
  assert.equal(response.headers.get("cache-control"),"private, no-store");
  const body = await response.json();
  assert.deepEqual(Object.keys(body),["resumo"]);
  assert.match(body.resumo,/46.*20.*22.*sugerida é de 2\..*unidade/);
  assert.equal(mock.calls.length,1);
  assert.equal(mock.calls[0].options.signal.reason,deadline.signal.reason);
});

test("indisponibilidade do provedor mantém pendências e não inventa ofertas ou metas",async t=>{
  const mock=fixture(t,8);
  mock.provider=()=>new Response("provider-secret",{status:502});
  const summary=async item=>{
    const response=await send(item);
    assert.equal(response.status,200);
    const body=await response.json();
    assert.deepEqual(Object.keys(body),["resumo"]);
    assert.doesNotMatch(body.resumo,/provider-secret|undefined|null|R\$/);
    return body.resumo;
  };
  assert.match(await summary(comparison),/anunciado foi 23.*custos.*8%/);
  const complete=await summary({...comparison,base_comparacao:"custo_unitario_completo",
    melhor_custo_comparado:19.55,economia_percentual:null});
  assert.match(complete,/completo foi 19,55/);
  assert.doesNotMatch(complete,/economia/);
  const pending=await summary({...comparison,pendente:true});
  assert.match(pending,/pendente/);
  assert.doesNotMatch(pending,/23|8%/);
  const insufficient=await summary({...demand,situacao:"dados_insuficientes",vendas_periodo:null});
  assert.match(insufficient,/insuficientes/);
  assert.doesNotMatch(insufficient,/vendida|alvo|sugerida/);
  mock.provider=()=>{throw new TypeError("provider-secret");};
  assert.match(await summary({...demand,unidade_pendente:false}),/sugerida é de 3/);
  assert.equal(mock.calls.length,5);
});

test("cancelamento do cliente impede envio ou interrompe a chamada em curso",async t=>{
  const mock=fixture(t,7);
  const controller=new AbortController();
  mock.provider=({signal})=>{
    controller.abort();
    signal.throwIfAborted();
  };
  const first=await send(comparison,{signal:controller.signal});
  assert.equal(first.status,502);
  assert.equal(mock.calls[0].options.signal.reason,controller.signal.reason);
  const second=await send(comparison,{signal:controller.signal});
  assert.equal(second.status,502);
  assert.equal(mock.calls.length,1);
});

test("não repassa erros, campos extras ou textos incompletos do provedor",async t=>{
  const mock = fixture(t,3);
  for (const [status, response] of [
    [429,new Response("provider-secret",{status:429})],
    [502,new Response("provider-secret",{status:401})],
    [502,new Response("provider-secret",{status:403})],
    [502,new Response("provider-secret",{status:400})],
    [200,completed([{type:"output_text",text:"parcial"}],"incomplete")],
    [200,completed([{type:"output_text",text:"x".repeat(801)}])],
    [200,new Response("invalid json")],
  ]) {
    mock.provider=()=>response;
    const result = await send(comparison);
    assert.equal(result.status,status);
    const body=await result.text();
    if (status===200) assert.match(body,/resumo/);
    if (status===429) {
      const {detail,resumo}=JSON.parse(body);
      assert.match(detail,/OpenAI atingiu o limite/);
      assert.match(resumo,/preço unitário anunciado foi 23.*8%/);
    }
    assert.doesNotMatch(body,/provider-secret|parcial/);
  }
});

test("limita rajadas do proprietário mesmo alternando agentes", async t=>{
  const mock=fixture(t,4);
  for (let i=0; i<12; i++) assert.equal((await send(i%2 ? demand : comparison)).status,200);
  const result=await send(demand);
  assert.equal(result.status,429);
  assert.equal(result.headers.get("cache-control"),"private, no-store");
  await assert.rejects(demandResponse(result),{
    status:429, message:/Limite de explicações/, resumo:/Saldo atual de 1.*sugerida é de 3/
  });
  assert.equal(mock.calls.length,12);
});

function prioritize(itens, signal) {
  return proxyPixmeDemand(new Request(path.replace("explicacoes","prioridades")+"rr-motos", {
    method:"POST", signal, headers:{authorization:"Bearer session.test","content-type":"application/json"},
    body:JSON.stringify({itens}),
  }), ["prioridades"]);
}

test("prioridades consideram a janela por peça e excluem itens sem necessidade de compra", () => {
  const rows = [
    {...demand, sku:"lento", vendas_periodo:12, resultado_cobertura:{adaptativa:{janela_dias:365}}},
    {...demand, sku:"rapido", vendas_periodo:6, resultado_cobertura:{adaptativa:{janela_dias:90}}},
    {...demand, sku:"ruptura", situacao:"em_ruptura", saldo:0},
    {...demand, quantidade:0}, {...demand, situacao:"dados_insuficientes"},
  ];
  const {rows:chosen, itens} = priorityCandidates([rows.slice(0,2), rows.slice(2)], 180);
  assert.deepEqual(chosen.map(row=>row.sku), ["ruptura","rapido","lento"]);
  assert.deepEqual(itens.map(item=>item.janela_dias), [180,90,365]);
  assert.ok(itens.every(item=>!item.sku && item.unidade_pendente));
  assert.equal(priorityCandidates([Array(60).fill(demand)]).rows.length, 50);
  const slow = {...demand, unidade:"UN", vendas_periodo:30, consumo_medio:0.1};
  const fast = {...demand, unidade:"UN", vendas_periodo:12, consumo_medio:0.3, unidade_demanda_nao_validada:true};
  const chosenByRate = priorityCandidates([[slow, fast]], 180);
  assert.deepEqual(chosenByRate.rows,[fast,slow]);
  assert.deepEqual(chosenByRate.itens.map(item=>item.unidade_pendente),[true,false]);
});

test("Luna escolhe somente índices de candidatos válidos após validar a loja", async t=>{
  const mock = fixture(t,5);
  const items = Array.from({length:50}, (_, i)=>({...demand, sku:"privado", descricao:"privado", saldo:i, consumo_medio:0.2}));
  mock.linked = false;
  assert.equal((await prioritize(items)).status,403);
  mock.linked = true;
  for (const invalid of [[], [...items,demand], [{...demand,quantidade:0}], [{...demand,situacao:"dados_insuficientes"}]]) {
    assert.equal((await prioritize(invalid)).status,400);
  }
  assert.equal(mock.calls.length,0);
  mock.provider = ()=>completed([{type:"output_text",text:'{"indices":[4,3,2,1,0]}'}]);
  const result = await (await prioritize(items)).json();
  assert.equal(result.origem,"luna");
  assert.deepEqual(result.indices,[4,3,2,1,0]);
  assert.equal(result.motivos.length,5);
  assert.doesNotMatch(mock.calls[0].options.body,/privado|rr-motos|11111111|session.test/);
  const body = JSON.parse(mock.calls[0].options.body);
  assert.equal(body.model,"gpt-6-luna");
  assert.equal(body.store,false);
  assert.equal(body.text.format.type,"json_object");
  assert.match(body.input,/\bJSON\b/i);
  assert.equal(JSON.parse(body.input.split("\n")[1]).length,50);
  assert.equal(JSON.parse(body.input.split("\n")[1])[0].consumo_medio,0.2);
});

test("índices inválidos e indisponibilidade do Luna acionam prioridade local", async t=>{
  const mock = fixture(t,6);
  const items = [demand,{...demand,situacao:"em_ruptura",saldo:0}];
  for (const indices of [[1,1],[-1,0],[0,2],[0,0.5],[1],["0",1]]) {
    mock.provider=()=>completed([{type:"output_text",text:JSON.stringify({indices})}]);
    const result=await (await prioritize(items)).json();
    assert.equal(result.origem,"vertice");
    assert.deepEqual(result.indices,[1,0]);
  }
  mock.provider=()=>new Response(null,{status:429});
  assert.equal((await (await prioritize(items)).json()).origem,"vertice");
  const controller = new AbortController();
  mock.provider=()=>{controller.abort(); return new Response(null,{status:500});};
  assert.equal((await prioritize(items,controller.signal)).status,502);
});
