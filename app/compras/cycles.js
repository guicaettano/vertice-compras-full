"use client";

import { useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Review } from "./demand";
import { Analyze } from "./mvp";
import DirectComparison from "./direct-comparison";
import Sales from "./sales";
import AgentNavigation from "./agent-navigation";
import "./cycles.css";

const headings={vendas:"Análise de demanda",demanda:"Lista de pedidos",comparacao:"Comparar preços"};
const stores = {"rr-motos":"R&R Motos", "rr-autopecas":"R&R Autopeças"};
const unidentifiedAuthor="Operador não identificado";
const statusText = {
  em_revisao:"Lista em revisão", sem_necessidade:"Sem necessidade", recebida:"Lista congelada",
  em_cotacao:"Em cotação", proposta_pronta:"Proposta pronta", aprovada:"Aprovada",
  confirmada:"Confirmada", entregue:"Entregue",
};

async function call(path, data, method, key) {
  const headers = {};
  const multipart = data instanceof FormData;
  if (data && !multipart) headers["content-type"]="application/json";
  if (key) headers["idempotency-key"]=key;
  const response = await fetch("/api/compras/v1/"+path, {
    cache:"no-store", headers, method:method || (data ? "POST" : "GET"),
    body:multipart ? data : JSON.stringify(data),
  });
  const result=await response.json();
  if (!response.ok) {
    const detail=result.detail;
    const message=typeof detail==="string" ? detail : Array.isArray(detail)
      ? detail.map(issue=>issue.loc?.slice(1).join(" · ")+" — "+issue.msg).join(". ") : "Revise os dados enviados.";
    throw Object.assign(new Error(message), {status:response.status});
  }
  return result;
}

function readPolicy(store) {
  return call("configuracoes?loja_id="+encodeURIComponent(store));
}

const listDateFormat=new Intl.DateTimeFormat("pt-BR",{timeZone:"America/Bahia",dateStyle:"short",timeStyle:"short"});

export default function Cycles() {
  const [c,setCycle]=useState(null);
  const [author,setAuthor]=useState("");
  const [busy,setBusy]=useState(false);
  const [progress,setProgress]=useState("Carregando compras…");
  const [error,setError]=useState("");
  const [notice,setNotice]=useState("");
  const [stale,setStale]=useState(false);
  const [page,setPage]=useState("vendas");
  const [activeStore,setActiveStore]=useState("rr-motos");
  const [loadingList,setLoadingList]=useState(false);
  const [draftGeneration,setDraftGeneration]=useState(0);
  const lock=useRef(false);
  const draftPending=useRef(false);
  const creation=useRef({});
  const heading=useRef(null);
  const namedAuthor=author.trim();
  const auditAuthor=namedAuthor || unidentifiedAuthor;

  async function run(operation, message="Aguardando conclusão da operação…") {
    if(lock.current) return;
    lock.current=true;
    setProgress(message);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await operation();
    } catch(e) {
      if(e.status===409 && c) setStale(true);
      setError(e.status ? e.message : "Conexão interrompida. Atualize a consulta antes de repetir a ação.");
      heading.current?.scrollIntoView({block:"start"});
    } finally {
      setBusy(false);
      lock.current=false;
    }
  }

  function show(next) {
    history.replaceState(null,"","/compras?aba=demanda");
    setCycle(next.demanda_atualizada_em ? next : {...next,demanda_atualizada_em:c?.demanda_atualizada_em});
    setStale(false);
    setPage("demanda");
    heading.current?.scrollIntoView({block:"start"});
  }

  function canLeaveDraft() {
    return !draftPending.current || window.confirm(
      "Há ajustes de quantidade não salvos. Deseja continuar e descartar os ajustes?"
    );
  }

  function loadActive() {
    const discardDraft=draftPending.current;
    if(!canLeaveDraft()) return;
    return run(async()=>{
      const list=await call("ciclos/lista-ativa?loja_id="+encodeURIComponent(activeStore));
      if(discardDraft) setDraftGeneration(value=>value+1);
      if(list) show(list);
      else setCycle(null);
      setNotice("Lista consultada.");
    },"Carregando lista de pedidos…");
  }

  useEffect(()=>{
    const query=new URL(location.href).searchParams;
    const tab=query.get("aba");
    const initial=Object.hasOwn(headings,tab) ? tab : "vendas";
    setPage(initial);
    setAuthor(sessionStorage.getItem("vertice-comprador") || "");
    const savedStore=localStorage.getItem("vertice-lista-loja");
    if(Object.hasOwn(stores,savedStore)) setActiveStore(savedStore);
  },[]);

  useEffect(()=>{
    if(page!=="demanda") return;
    function beforeUnload(event) {
      if (!draftPending.current) return;
      event.preventDefault();
      event.returnValue=true;
    }
    window.addEventListener("beforeunload",beforeUnload);
    return ()=>window.removeEventListener("beforeunload",beforeUnload);
  },[page]);

  useEffect(()=>{
    if(page!=="demanda") return;
    let active=true;
    let pending=false;
    async function refresh() {
      if(pending || lock.current || draftPending.current) return;
      pending=true;
      if(!c) setLoadingList(true);
      try {
        const list=await call("ciclos/lista-ativa?loja_id="+encodeURIComponent(activeStore));
        if(!active || lock.current || draftPending.current) return;
        if(list?.id!==c?.id || list?.versao!==c?.versao) {
          setCycle(list);
          setStale(false);
        }
        if(!stale || list?.id!==c?.id || list?.versao!==c?.versao) setError("");
      } catch(e) {
        if(active && !lock.current) setError(e.message);
      } finally {
        pending=false;
        if(active) setLoadingList(false);
      }
    }
    refresh();
    const timer=setInterval(refresh,60_000);
    return ()=>{active=false;clearInterval(timer);setLoadingList(false);};
  },[page,activeStore,c?.id,c?.versao,stale]);

  function navigate(next) {
    if(!canLeaveDraft()) return;
    setPage(next);
    setError("");
    setNotice("");
    history.replaceState(null,"","/compras?aba="+next);
  }

  function create(demand) {
    return run(async()=>{
      const body={...demand,autor:auditAuthor};
      const digest=JSON.stringify(body);
      if(creation.current.digest!==digest) creation.current={digest,key:crypto.randomUUID()};
      const created=await call("ciclos/analisar",body,"POST",creation.current.key);
      creation.current={};
      setActiveStore(created.loja_id);
      localStorage.setItem("vertice-lista-loja",created.loja_id);
      show(created);
      setNotice("Lista salva.");
    },"Consultando os dados e calculando a demanda…");
  }

  function compareQuotes(form, done) {
    return run(async()=>done(await call("cotacoes/comparar",form)),"Lendo as cotações e comparando as ofertas…");
  }

  function update(action,payload) {
    if(action!=="linhas/ajustar") return;
    return run(async()=>{
      const next=await call("ciclos/"+c.id+"/linhas/ajustar",{
        ...payload,versao_esperada:c.versao,autor:auditAuthor,
      });
      show(next);
      setNotice("Alterações salvas.");
    });
  }

  const operational=page==="demanda";
  return <main className="buy cycles">
    <AgentNavigation page={page} busy={busy} navigate={navigate}/>
    <section className="sky">
      <div><h1>{headings[page]}</h1>
        {operational && c && <p>{c.loja_nome || stores[c.loja_id] || c.loja_id} · {statusText[c.status] || c.status}</p>}
      </div>
    </section>
    {(operational || page==="vendas") && <header ref={heading} className="cycle-tools">
      <label>Seu nome (opcional)<input value={author} maxLength={150} autoComplete="name"
        disabled={busy} onChange={e=>{setAuthor(e.target.value);sessionStorage.setItem("vertice-comprador",e.target.value);}} placeholder="Nome completo"/></label>
      {page==="vendas" && <button disabled={busy} onClick={()=>{
        if (c?.loja_id!==activeStore) setCycle(null);
        navigate("demanda");
      }}>Consultar última análise</button>}
      {operational && c && <button disabled={busy} onClick={loadActive}><RefreshCw size={15}/>Atualizar compra</button>}
      {page==="demanda" && <label>Loja<select value={activeStore} disabled={busy} onChange={event=>{
        if(!canLeaveDraft()) return;
        const store=event.target.value;
        localStorage.setItem("vertice-lista-loja",store);
        setActiveStore(store);
        setCycle(null);
        setStale(false);
        setError("");
      }}>{Object.entries(stores).map(([id,name])=><option key={id} value={id}>{name}</option>)}</select></label>}
    </header>}
    <div role="status">{busy?progress:loadingList?"Carregando lista de pedidos…":notice}</div>
    {error && <div role="alert">{error} {stale && operational && "Atualize a compra antes de tentar novamente."}</div>}
    <fieldset disabled={busy || (operational && stale)} aria-busy={busy}>
      {page==="vendas" && <Sales selection={activeStore} setStore={store=>{
        setActiveStore(store);
        localStorage.setItem("vertice-lista-loja",store);
      }} analyzeForm={store=><Analyze {...{stores,readPolicy}} fixedStore={store}
        analyze={create}/>}/>}
      {page==="demanda" && c?.demanda_atualizada_em &&
        <p>Atualizada em {listDateFormat.format(new Date(c.demanda_atualizada_em))} · Atualização automática a cada 24 horas</p>}
      {page==="demanda" && (c ? <Review key={c.id+"-"+draftGeneration} c={c} update={update} draftPending={draftPending}
        openQuotes={()=>navigate("comparacao")}/> : !loadingList && <article>
        <p>Gere a lista a partir da análise de estoque e vendas.</p>
        <button className="go" onClick={()=>navigate("vendas")}>Analisar estoque e vendas</button>
      </article>)}
      {page==="comparacao" && <DirectComparison compare={compareQuotes}/>}
    </fieldset>
  </main>;
}
