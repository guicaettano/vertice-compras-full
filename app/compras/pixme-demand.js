"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { demandPage, demandRows, demandValues, loadDemandPages, visibleDemandPage,
  demandResponse as data, pollDemand, revokeAccess, demandFetch, pendingSubmission, finishSubmission } from "@/lib/pixme-demand-result.mjs";
import { Analyze } from "./mvp";
import { priorityCandidates } from "@/lib/pixme-priorities.mjs";
import Sales from "./sales";
import AgentNavigation from "./agent-navigation";
import DirectComparison from "./direct-comparison";
import PixmeExplanation from "./pixme-explanation";
import "./cycles.css";

const parentOrigin = process.env.NEXT_PUBLIC_PIXME_FRAME_ORIGIN;
const stores = {"rr-motos":"R&R Motos", "rr-autopecas":"R&R Autopeças"};
const api = "/api/pixme/demanda/";

function QuoteComparison({store, request, busy, setBusy}) {
  const [error,setError] = useState("");
  const pending = useRef(null);
  useEffect(()=>()=>{
    pending.current?.abort();
    setBusy(false);
  },[setBusy]);

  async function compare(form, done) {
    if (busy || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    try {
      const multipart = new Response(form);
      const body = await multipart.arrayBuffer();
      if (body.byteLength > 4*1024*1024) throw new Error("Reduza os arquivos. O envio completo deve ter até 4 MiB.");
      controller.signal.throwIfAborted();
      const response = await request(api+"cotacoes/comparar?loja_id="+encodeURIComponent(store),{
        method:"POST",body,headers:multipart.headers,store,signal:controller.signal,
      });
      const result = await data(response);
      if (!controller.signal.aborted) done(result);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message);
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <fieldset disabled={busy} aria-busy={busy}>
    {busy && <p role="status">Comparando as cotações…</p>}
    {error && <p role="alert">{error}</p>}
    <DirectComparison compare={compare} hosted
      explain={item=><PixmeExplanation store={store} request={request} item={item}/>}/>
  </fieldset>;
}

function SalesEvidence({line}) {
  const history = line.resultado_cobertura?.adaptativa;
  if (!history) return line.vendas_periodo ?? "—";
  const giro = {alto:"alto", medio:"médio", baixo:"baixo"}[history.giro];
  return <details className="sales-evidence">
    <summary>{line.vendas_periodo ?? "—"} em {history.janela_dias} dias</summary>
    {giro && <p>Giro {giro}</p>}
    {history.dias_com_vendas_90 != null && <p>Dias com vendas nos últimos 90 dias · {history.dias_com_vendas_90}</p>}
    {line.consumo_medio != null && <p>Consumo diário · {Number(line.consumo_medio).toLocaleString("pt-BR",{maximumFractionDigits:4})}</p>}
    {[30,90,180,365].map(days=><p key={days}>
      {days} dias · {history["vendas_"+days] ?? "—"} vendas
    </p>)}
    {history.pesos?.length===3 && <p>Peso da média diária por faixa</p>}
    {history.pesos?.length===3 && ["1 a 30","31 a 90","91 a 180"].map((range,index)=>
      <p key={range}>{range} dias · {history.pesos[index]*100}%</p>)}
  </details>;
}

function PrioritySelection({job, request, onSelect}) {
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const pending = useRef(null);
  useEffect(()=>()=>pending.current?.abort(),[]);
  const {rows,itens} = useMemo(()=>priorityCandidates(job.pages,job.resultado.filtros?.janela_dias),
    [job.pages,job.resultado.filtros?.janela_dias]);
  if (!rows.length) return null;

  async function prioritize() {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    try {
      const store = job.resultado.loja_id;
      const result = await data(await request(api+"prioridades?loja_id="+encodeURIComponent(store),{
        method:"POST", headers:{"content-type":"application/json"}, store,
        body:JSON.stringify({itens}), signal:controller.signal,
      }));
      if (controller.signal.aborted) return;
      const {indices,origem,motivos} = result;
      if (!["luna","vertice"].includes(origem) || !Array.isArray(indices) || !indices.length ||
          indices.length>5 || new Set(indices).size!==indices.length ||
          !indices.every(index=>Number.isInteger(index) && rows[index]) ||
          !Array.isArray(motivos) || motivos.length!==indices.length || !motivos.every(reason=>typeof reason==="string")) {
        throw new Error("A seleção de prioridades está incompleta. Tente novamente.");
      }
      onSelect({origem, rows:indices.map(index=>rows[index]), motivos});
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message);
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section className="cycle-block">
    <button type="button" disabled={busy} onClick={prioritize}>
      {busy ? "Selecionando prioridades…" : "Priorizar compras com GPT-6 Luna"}
    </button>
    <p>O Luna seleciona até 5 peças entre {rows.length} candidatas da análise completa.
      {" "}A OpenAI recebe apenas os indicadores de estoque e vendas, sem nomes ou códigos.</p>
    {error && <p role="alert">{error}</p>}
  </section>;
}

function DemandResult({job, busy, retry, request}) {
  const [scope,setScope] = useState("compra");
  const [query,setQuery] = useState("");
  const [requested,setPage] = useState(1);
  const [priorities,setPriorities] = useState(null);
  const {resumo,loja_id} = job.resultado;
  const loaded = job.pages.filter(Boolean).length;
  const complete = loaded === job.total_paginas;
  const filtered = useMemo(()=>demandRows(job.pages,scope,query),[job.pages,scope,query]);
  const ranked = scope==="prioridades" && priorities;
  const lines = ranked ? priorities.rows : filtered;
  const {total,page,visible} = visibleDemandPage(lines,requested);
  return <article>
    <h2>Resultado da análise · {stores[loja_id]}</h2>
    <p>{job.total_linhas.toLocaleString("pt-BR")} produtos analisados.</p>
    {resumo && <ul className="cycle-metrics" aria-label="Resumo da demanda">
      <li><strong>{resumo.produtos_com_necessidade}</strong> para comprar</li>
      <li><strong>{resumo.produtos_em_ruptura}</strong> em ruptura</li>
      <li><strong>{resumo.produtos_aguardando_conferencia}</strong> com dados pendentes</li>
    </ul>}
    <p>Confira as unidades a confirmar no ERP antes de cotar. Um traço indica que faltam dados para calcular a reposição.</p>
    {job.resultado.filtros?.janela_dias===365 && <p className="warning">
      O histórico de vendas pode estar incompleto. Sem dados diários de disponibilidade,
      dias sem vendas podem incluir períodos de falta de estoque.
    </p>}
    <p>Ao pedir uma explicação, você envia à OpenAI apenas os indicadores daquela linha. Confira a resposta com os dados da análise.</p>
    {!complete && <p role="status">
      {busy ? "Carregando" : "Carregamento interrompido"} · {loaded} de {job.total_paginas} páginas.
      {" "}A lista e a busca são parciais até o fim do carregamento.
      {!busy && <button type="button" onClick={retry}>Retomar carregamento</button>}
    </p>}
    {complete && !busy && <PrioritySelection job={job} request={request} onSelect={result=>{
      setPriorities(result);
      setScope("prioridades");
      setQuery("");
      setPage(1);
    }}/>}
    {ranked && <p role="status">{priorities.origem==="luna" ? "Prioridades do GPT-6 Luna" :
      "Prioridades automáticas do Vértice · o Luna está indisponível"}</p>}
    <div className="cycle-grid">
      <label>Buscar produto<input type="search" value={query} disabled={!!ranked} placeholder="SKU ou nome da peça"
        onChange={event=>{setQuery(event.target.value);setPage(1);}}/></label>
      <label>Mostrar<select value={scope} onChange={event=>{setScope(event.target.value);setQuery("");setPage(1);}}>
        {priorities && <option value="prioridades">Prioridades de compra</option>}
        <option value="compra">Para comprar</option>
        <option value="pendencias">Dados pendentes</option>
        <option value="todos">Todos os produtos</option>
      </select></label>
    </div>
    {lines.length === 0 ? <p>{complete ? "Nenhum produto neste filtro." : "Nenhum produto neste filtro até agora."}</p> :
      <div className="scroll" tabIndex={0} role="region" aria-label="Itens analisados">
        <table><thead><tr>{["SKU","Peça","Unidade","Vendas","Saldo","Alvo","Quantidade","Situação"].map(label=>
          <th scope="col" key={label}>{label}</th>)}</tr></thead><tbody>
          {visible.map((line,index)=>{
            const values = demandValues(line);
            return <tr key={line.sku}>
              <td>{line.sku}</td><td className="match">{ranked && <strong>{index+1}º · </strong>}{line.descricao}</td>
              <td className="match">{values.unit}
                {line.unidade_demanda_nao_validada && <p>Confira a equivalência entre as unidades de venda e estoque antes de cotar.</p>}
              </td>
              <td><SalesEvidence line={line}/></td><td>{line.saldo}</td><td>{values.target}</td>
              <td><strong>{values.quantity}</strong></td>
              <td className="match"><strong>{line.situacao_rotulo}</strong><br/>{line.motivo_sugestao}
                {ranked && <p>{priorities.motivos[index]}</p>}
                <PixmeExplanation store={loja_id} request={request} line={line} period={job.resultado.filtros?.janela_dias}/>
              </td>
            </tr>;
          })}
        </tbody></table>
      </div>}
    {total > 1 && <footer aria-label="Paginação dos itens analisados">
      <button type="button" disabled={page<=1} onClick={()=>setPage(page-1)}>Anterior</button>
      <span>Página {page} de {total} · {lines.length} produtos{!complete && " até agora"}</span>
      <button type="button" disabled={page>=total} onClick={()=>setPage(page+1)}>Próxima</button>
    </footer>}
  </article>;
}

export default function PixmeDemand() {
  const accessToken = useRef(null);
  const sessionScope = useRef(null);
  const operation = useRef(null);
  const creation = useRef(new Map());
  const discovery = useRef(null);
  const [allowed,setAllowed] = useState([]);
  const [page,setPage] = useState("vendas");
  const [comparing,setComparing] = useState(false);
  const [selection,setStore] = useState(null);
  const store = allowed.includes(selection) ? selection : allowed[0];
  const [sessionError,setSessionError] = useState("");
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [result,setResult] = useState(null);

  const revoke = useCallback((store,discoveryDenied=false)=>{
    if (revokeAccess({accessToken,sessionScope,operation,creation,discovery},store,discoveryDenied)) {
      setBusy(false);
      setError("");
    }
    setAllowed(current=>store ? current.filter(id=>id!==store) : []);
    setResult(current=>!store || current?.resultado.loja_id===store ? null : current);
  },[]);

  const request = useCallback(async (url, options={}) => {
    const scope = sessionScope.current;
    if (!scope) throw new Error("Entre no Pixme para consultar o Vértice.");
    const headers = new Headers(options.headers);
    if (accessToken.current) headers.set("Authorization", "Bearer "+accessToken.current);
    const signal = options.signal ? AbortSignal.any([options.signal,scope.signal]) : scope.signal;
    const response = await demandFetch(url,{...options,headers,signal,cache:"no-store",credentials:"omit"});
    signal.throwIfAborted();
    if (response.status === 401 || response.status === 403) {
      const store = options.store ?? new URL(url,window.location.href).searchParams.get("loja_id");
      revoke(response.status === 401 ? null : store,response.status === 403 && !store);
      const message = response.status === 401 ? "Entre no Pixme para consultar o Vértice." :
        "Seu usuário não tem acesso a esta loja.";
      setSessionError(message);
      throw Object.assign(new Error(message),{status:response.status});
    }
    return response;
  },[revoke]);

  useEffect(()=>{
    async function receive(event) {
      if (event.source !== window.parent || event.origin !== parentOrigin ||
        event.data?.type !== "pixme:procurement-session") return;
      const token = event.data.accessToken;
      if (token === null) {
        revoke(null);
        setSessionError("Entre no Pixme para consultar o Vértice.");
        return;
      }
      if (typeof token !== "string") return;
      if (token !== accessToken.current) {
        revoke(null);
        sessionScope.current = new AbortController();
        accessToken.current = token;
      }
      discovery.current?.abort();
      const controller = new AbortController();
      discovery.current = controller;
      try {
        const response = await data(await request(api+"pixme/lojas",{signal:controller.signal}));
        if (controller.signal.aborted) return;
        const authorized = response.lojas;
        if (operation.current && !authorized.includes(operation.current.store)) {
          revoke(operation.current.store);
        }
        for (const store of creation.current.keys()) {
          if (!authorized.includes(store)) creation.current.delete(store);
        }
        setResult(current=>current && authorized.includes(current.resultado.loja_id) ? current : null);
        setAllowed(authorized);
        setSessionError("");
      } catch (failure) {
        if (controller.signal.aborted) return;
        revoke(null);
        setSessionError(failure.message);
      }
    }
    window.addEventListener("message",receive);
    window.parent.postMessage({type:"vertice:procurement-ready"},parentOrigin);
    return ()=>{
      window.removeEventListener("message",receive);
      revokeAccess({accessToken,sessionScope,operation,creation,discovery},null);
    };
  },[request,revoke]);

  const readPolicy = useCallback(async store =>
    data(await request(api+"configuracoes?loja_id="+encodeURIComponent(store))),[request]);

  async function readJob(id, store, signal, page=1) {
    const query = new URLSearchParams({loja_id:store,pagina:page});
    return data(await request(api+"ciclos/analises/"+encodeURIComponent(id)+"?"+query,{signal}));
  }

  async function analyze(store, payload, cached) {
    if (operation.current) return;
    const controller = new AbortController();
    operation.current = {controller,store};
    setBusy(true);
    setError("");
    if (!cached) setResult(null);
    try {
      if (cached) {
        await collect(cached,controller.signal);
        return;
      }
      let submitted;
      if (payload) {
        const body = JSON.stringify(payload);
        const attempt = pendingSubmission(creation,store,body);
        submitted = await data(await request(api+"ciclos/analisar",{
          method:"POST",headers:{"content-type":"application/json","idempotency-key":attempt.key},
          body,store,signal:controller.signal,
        }));
        controller.signal.throwIfAborted();
        attempt.jobId = submitted.id;
      } else {
        submitted = await data(await request(api+"ciclos/analises/atual?loja_id="+encodeURIComponent(store),
          {signal:controller.signal}));
        if (!submitted) throw new Error("Nenhuma análise registrada para esta loja.");
      }
      const job = await pollDemand(submitted.id,signal=>readJob(submitted.id,store,signal),controller.signal);
      if (controller.signal.aborted) return;
      finishSubmission(creation,job,store);
      if (job.status !== "concluida" || !job.resultado) throw new Error(job.detail || "A análise não foi concluída.");
      if (job.id !== submitted.id || job.resultado.loja_id !== store) throw new Error("Análise de outra loja ou solicitação.");
      const first = {...job,pages:[demandPage(job,job,1)]};
      setResult(first);
      await collect(first,controller.signal);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message);
    } finally {
      if (operation.current?.controller === controller) {
        operation.current = null;
        setBusy(false);
      }
    }
  }

  async function collect(job, signal) {
    await loadDemandPages(job,job.pages,
      (page, pageSignal)=>readJob(job.id,job.resultado.loja_id,pageSignal,page),
      signal,pages=>setResult(current=>current?.id===job.id ? {...current,pages} : current));
  }

  return <main className="buy cycles">
    <AgentNavigation page={page} navigate={setPage} busy={busy || comparing}/>
    <h1>{page==="comparacao" ? "Comparar preços" : "Análise de demanda"}</h1>
    {sessionError && <p role="alert">{sessionError}</p>}
    {!allowed.length && !sessionError && <p role="status">Aguardando a sessão do Pixme…</p>}
    {store && page==="comparacao" && <>
      <label>Loja<select value={store} disabled={comparing} onChange={event=>setStore(event.target.value)}>
        {allowed.map(id=><option key={id} value={id}>{stores[id]}</option>)}
      </select></label>
      <QuoteComparison key={store} store={store} request={request} busy={comparing} setBusy={setComparing}/>
    </>}
    {store && page==="vendas" && <>
    <Sales request={request} apiBase={api} allowedStores={allowed} selection={store} setStore={setStore} storeLocked={busy} analyzeForm={store=>
      <fieldset disabled={busy}>
        <Analyze adaptive key={store} {...{stores,readPolicy}} analyze={payload=>analyze(store,payload)} fixedStore={store}/>
        <button type="button" onClick={()=>analyze(store)}>Consultar última análise</button>
      </fieldset>}/>
    {busy && !result && <p role="status">Analisando a demanda da loja…</p>}
    {error && <p role="alert">{error}</p>}
    {result && store===result.resultado.loja_id && <DemandResult key={result.id}
      job={result} request={request} busy={busy} retry={()=>analyze(result.resultado.loja_id,null,result)}/>}
    </>}
  </main>;
}
