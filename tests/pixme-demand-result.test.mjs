import test from "node:test";
import assert from "node:assert/strict";
import { demandPage, demandRows, demandValues, loadDemandPages, visiblePageSize,
  revokeAccess, pollDemand, demandResponse, visibleDemandPage, demandFetch, pendingSubmission, finishSubmission } from "../lib/pixme-demand-result.mjs";

const rows = Array.from({length:6552}, (_, index) => ({
  sku:String(index), descricao:"Peça "+index, unidade:"?", prioridade:1,
  quantidade:index >= 6274 ? 1 : 0, alvo:index >= 6274 ? 1 : 0,
  vendas_periodo:index >= 6274 ? index : null,
  situacao:index < 5749 ? "dados_insuficientes" : "estoque_saudavel",
}));
function page(number) {
  return {id:"job", status:"concluida", pagina:number, total_linhas:6552, total_paginas:27,
    resultado:{loja_id:"rr-motos",linhas:rows.slice((number-1)*250, number*250)}};
}
const first = page(1);
const cached = [demandPage(first,first,1)];

test("carrega uma vez cada página, limita concorrência e filtra globalmente", async () => {
  let active = 0, peak = 0, pages;
  const calls = [];
  await loadDemandPages(first,cached,async number=>{
    calls.push(number);
    peak = Math.max(peak,++active);
    await Promise.resolve();
    active--;
    return page(number);
  },new AbortController().signal,value=>{pages=value;});
  assert.equal(peak,2);
  assert.deepEqual(calls,Array.from({length:26},(_,i)=>i+2));
  const purchases = demandRows(pages,"compra","");
  assert.equal(purchases.length,278);
  assert.equal(purchases[0].sku,"6551");
  assert.equal(purchases.slice(5*visiblePageSize).length,28);
  assert.equal(demandRows(pages,"pendencias","").length,5749);
  assert.equal(demandRows(pages,"todos","").length,6552);
  assert.equal(demandRows(pages,"todos"," PEÇA 6551 ")[0].sku,"6551");
  assert.equal(demandRows(pages,"compra","4843").length,0);
});

test("dados insuficientes não viram zero e unidade incerta fica sinalizada",()=>{
  assert.deepEqual(demandValues(rows[4843]),{unit:"A confirmar",target:"—",quantity:"—"});
  assert.deepEqual(demandValues({...rows[6100],unidade:"UN"}),{unit:"UN",target:0,quantity:0});
});

test("prioriza consumo médio diário e sinaliza unidade incompatível mesmo com unidade cadastrada",()=>{
  const slow = {...rows[6500], unidade:"UN", vendas_periodo:30, consumo_medio:0.1};
  const fast = {...rows[6501], unidade:"UN", vendas_periodo:12, consumo_medio:0.3, unidade_demanda_nao_validada:true};
  assert.deepEqual(demandRows([[slow,fast]],"compra",""),[fast,slow]);
  assert.equal(demandValues(fast).unit,"A confirmar");
  assert.equal(demandValues(slow).unit,"UN");
});

test("recusa outra loja, outro trabalho e página incompleta",()=>{
  for (const bad of [{...page(2),id:"outro"}, {...page(2),resultado:{...page(2).resultado,loja_id:"outra"}},
    {...page(2),resultado:{...page(2).resultado,linhas:[]}},page(3)]) {
    assert.throws(()=>demandPage(first,bad,2));
  }
});

test("retoma somente páginas ausentes e ignora respostas tardias após cancelamento",async()=>{
  const controller = new AbortController();
  let latest = cached;
  const save = pages=>{latest=pages;};
  await assert.rejects(loadDemandPages(first,cached,async number=>{
    if(number===3) throw new Error("rede");
    return page(number);
  },controller.signal,save),/rede/);
  const existing = latest.slice();
  await loadDemandPages(first,latest,async number=>{
    assert.equal(existing[number-1],undefined);
    return page(number);
  },controller.signal,save);
  assert.equal(latest.flat().length,6552);
  await assert.rejects(loadDemandPages(first,cached,async number=>{
    controller.abort();
    return page(number);
  },controller.signal,()=>assert.fail("resultado tardio")), {name:"AbortError"});
});

test("401 encerra sessão e operação, 403 cancela descoberta e preserva outra loja",()=>{
  const discovery = new AbortController(), controller = new AbortController(), session = new AbortController();
  const refs = {
    discovery:{current:discovery}, sessionScope:{current:session}, accessToken:{current:"teste"},
    operation:{current:{controller,store:"rr-motos"}}, creation:{current:new Map([["rr-motos",{key:"k"}]])},
  };
  assert.equal(revokeAccess(refs,"rr-autopecas"),false);
  assert.equal(discovery.signal.aborted,true);
  assert.equal(controller.signal.aborted,false);
  assert.equal(refs.creation.current.get("rr-motos").key,"k");
  assert.equal(refs.accessToken.current,"teste");
  assert.equal(revokeAccess(refs,null),true);
  assert.equal(session.signal.aborted,true);
  assert.equal(controller.signal.aborted,true);
  assert.equal(refs.creation.current.size,0);
  for(const [name,ref] of Object.entries(refs)) if(name!=="creation") assert.equal(ref.current,null);
  const retry = new AbortController();
  refs.operation.current={controller:retry,store:"rr-motos"};
  assert.equal(revokeAccess(refs,"rr-motos"),true);
  assert.equal(retry.signal.aborted,true);
  assert.equal(refs.operation.current,null);
});

test("polling tem limite e o cancelamento interrompe a espera",async()=>{
  const controller = new AbortController();
  let calls=0;
  const read=async()=>{calls++;return {id:"job",status:"executando"};};
  await assert.rejects(pollDemand("job",read,controller.signal,1,0),/Consultar última análise/);
  assert.equal(calls,2);
  const waiting = pollDemand("job",read,controller.signal,3,30000);
  await Promise.resolve();
  controller.abort();
  await assert.rejects(waiting,{name:"AbortError"});
  assert.equal(calls,3);
});

test("403 na descoberta limpa a operação e impede uma resposta tardia no escopo antigo",async()=>{
  const controller = new AbortController(), session = new AbortController(), discovery = new AbortController();
  const refs = {
    discovery:{current:discovery}, sessionScope:{current:session}, accessToken:{current:"teste"},
    operation:{current:{controller,store:"rr-motos"}}, creation:{current:new Map([["rr-motos",{key:"k"}]])},
  };
  const late = await demandFetch("/teste",{signal:session.signal},1000,async()=>({
    json:async()=>({lojas:["rr-motos"]}),ok:true,
  }));
  assert.equal(revokeAccess(refs,null,true),true);
  await assert.rejects(demandResponse(late),{name:"AbortError"});
  assert.equal(discovery.signal.aborted,true);
  assert.equal(controller.signal.aborted,true);
  assert.equal(refs.operation.current,null);
  assert.equal(session.signal.aborted,true);
  assert.equal(refs.sessionScope.current.signal.aborted,false);
  assert.equal(refs.accessToken.current,"teste");
  assert.equal(refs.creation.current.get("rr-motos").key,"k");
});

test("repetição reaproveita a chave apenas para mesma loja e corpo, mesmo após outra loja",()=>{
  const creation={current:new Map()};
  let number=0;
  const makeKey=()=>String(++number);
  const firstAttempt=pendingSubmission(creation,"rr-motos","body",makeKey);
  const second=pendingSubmission(creation,"rr-autopecas","body",makeKey);
  assert.notEqual(firstAttempt.key,second.key);
  assert.equal(pendingSubmission(creation,"rr-motos","body",makeKey),firstAttempt);
  assert.notEqual(pendingSubmission(creation,"rr-motos","alterado",makeKey).key,firstAttempt.key);
});

test("cancelamento durante leitura do corpo preserva a causa original",async()=>{
  const controller = new AbortController();
  const response=await demandFetch("/teste",{signal:controller.signal},1000,async()=>({
    ok:true,
    json:async()=>{controller.abort();throw new Error("leitura interrompida");},
  }));
  await assert.rejects(demandResponse(response),{name:"AbortError"});
  await assert.rejects(demandResponse({json:async()=>{throw new DOMException("prazo","TimeoutError");}}),
    {name:"TimeoutError"});
});

test("consulta da última análise preserva o POST incerto até confirmar o mesmo trabalho",()=>{
  const creation={current:new Map([["rr-motos",{key:"k"}]])};
  finishSubmission(creation,first,"rr-motos");
  assert.equal(creation.current.get("rr-motos").key,"k");
  creation.current.get("rr-motos").jobId="job";
  finishSubmission(creation,{...first,id:"outro"},"rr-motos");
  finishSubmission(creation,first,"rr-autopecas");
  finishSubmission(creation,{...first,status:"executando"},"rr-motos");
  assert.equal(creation.current.get("rr-motos").key,"k");
  finishSubmission(creation,first,"rr-motos");
  assert.equal(creation.current.size,0);
});

test("limite por requisição interrompe POST e coleta sem cancelar a sessão",async()=>{
  const session = new AbortController();
  const delayed=(_url,{signal})=>new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>resolve(new Response("{}")),100);
    signal.addEventListener("abort",()=>{clearTimeout(timer);reject(signal.reason);},{once:true});
  });
  for (const method of ["GET","POST"]) {
    await assert.rejects(demandFetch("/teste",{method,signal:session.signal},5,delayed),/demorou demais/);
    assert.equal(session.signal.aborted,false);
  }
});

test("resposta HTML do servidor recebe aviso amigável",async()=>{
  await assert.rejects(demandResponse(new Response("<html>Erro</html>",{status:502})),/Tente novamente/);
});

test("paginação parcial e completa limita linhas, trata zero, múltiplo exato e totais inválidos",()=>{
  assert.deepEqual(visibleDemandPage([],4),{page:1,total:0,visible:[]});
  const partial = visibleDemandPage(rows.slice(0,100),5);
  assert.equal(partial.page,2);
  assert.equal(partial.total,2);
  assert.equal(partial.visible.length,50);
  for(const count of [0,250,500]){
    const job={...first,total_linhas:count,total_paginas:Math.max(1,count/250),
      resultado:{...first.resultado,linhas:rows.slice(0,Math.min(count,250))}};
    assert.equal(demandPage(job,job,1).length,Math.min(count,250));
    assert.throws(()=>demandPage({...job,total_paginas:job.total_paginas+1},job,1));
    assert.throws(()=>demandPage(job,{...job,resultado:{...job.resultado,resumo:{produtos_analisados:count+1}}},1));
  }
});
