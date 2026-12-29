"use client";

import { useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, RefreshCw } from "lucide-react";

const stores = {
  "rr-motos": { name: "R&R Motos", erp: "CCI", source: "Firebird sincronizado pelo Estoque Operator" },
  "rr-autopecas": { name: "R&R Autopeças", erp: "TagPlus", source: "API TagPlus" },
};
const sections = {estoque: "Estoque", vendas: "Vendas"};
const storeTabs = Object.fromEntries(Object.entries(stores).map(([id, store]) => [id, store.name]));
const qty = new Intl.NumberFormat("pt-BR", {maximumFractionDigits: 6});
const money = new Intl.NumberFormat("pt-BR", {style: "currency", currency: "BRL"});
const localDate = new Intl.DateTimeFormat("pt-BR", {
  timeZone: "America/Bahia", dateStyle: "short", timeStyle: "short",
});

function currentMonth() {
  const parts = new Intl.DateTimeFormat("pt-BR", {
    timeZone: "America/Bahia", year: "numeric", month: "2-digit",
  }).formatToParts(new Date());
  return parts.find(part=>part.type==="year").value+"-"+parts.find(part=>part.type==="month").value;
}

function saleDate(value) {
  if (!value) return "—";
  const parts = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2}))?/.exec(value);
  if (!parts) return "—";
  if (parts[4] && /(?:Z|[+-]\d{2}:\d{2})$/.test(value)) {
    const timestamp = new Date(value.replace(" ","T"));
    if (!Number.isNaN(timestamp.getTime())) return localDate.format(timestamp);
  }
  return parts[3]+"/"+parts[2]+"/"+parts[1]+(parts[4] ? " "+parts[4] : "");
}

function formatted(value, formatter) {
  return value != null && Number.isFinite(Number(value)) ? formatter.format(Number(value)) : "—";
}

function TabList({label, prefix, items, active, activate, disabled=false}) {
  const entries = Object.entries(items);
  function navigate(event, index) {
    if (disabled) return;
    const last = entries.length - 1;
    const destinations = {
      ArrowLeft: index === 0 ? last : index - 1,
      ArrowRight: index === last ? 0 : index + 1,
      Home: 0,
      End: last,
    };
    if (!Object.hasOwn(destinations, event.key)) return;
    event.preventDefault();
    const [id] = entries[destinations[event.key]];
    activate(id);
    event.currentTarget.parentElement.querySelectorAll('[role="tab"]')[destinations[event.key]].focus();
  }

  return <div className="erp-tabs" role="tablist" aria-label={label}>
    {entries.map(([id, name], index) => <button key={id} type="button" role="tab" disabled={disabled}
      id={prefix+"-tab-"+id} aria-controls={prefix+"-panel-"+id}
      aria-selected={active===id} tabIndex={active===id ? 0 : -1}
      onClick={()=>activate(id)} onKeyDown={event=>navigate(event,index)}>{name}</button>)}
  </div>;
}

function RefreshButton({loading, refresh}) {
  return <button type="button" disabled={loading} onClick={refresh}><RefreshCw size={16}/>Atualizar</button>;
}

function Stock({store, request, apiBase}) {
  const [refresh,setRefresh] = useState(0);
  const [page,setPage] = useState(1);
  const [result,setResult] = useState(null);
  const [error,setError] = useState("");
  const [loading,setLoading] = useState(true);

  useEffect(()=>{
    const controller = new AbortController();
    const query = new URLSearchParams({loja_id:store,pagina:String(page)});
    setResult(null);
    setError("");
    setLoading(true);
    async function load() {
      try {
        const response = await request(apiBase+"estoque?"+query,{cache:"no-store",signal:controller.signal});
        const data = await response.json();
        if (!response.ok) throw new Error(typeof data.detail==="string" ? data.detail : "Não foi possível consultar o saldo.");
        if (!controller.signal.aborted) setResult(data);
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure instanceof TypeError || failure instanceof SyntaxError
          ? "O serviço de estoque não respondeu. Atualize para tentar novamente." : failure.message);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    load();
    return ()=>controller.abort();
  },[store,page,refresh,request,apiBase]);

  return <section aria-busy={loading} aria-label="Estoque da loja">
    <header className="erp-panel-header">
      <h3>Estoque sincronizado</h3>
      <RefreshButton loading={loading} refresh={()=>setRefresh(value=>value+1)}/>
    </header>
    {loading && <p role="status">Carregando estoque…</p>}
    {error && <p role="alert">{error}</p>}
    {result?.itens.length===0 && <p>Nenhum produto nesta página.</p>}
    {result?.itens.length>0 && <div className="scroll" tabIndex={0} role="region" aria-label="Tabela de estoque">
      <table><thead><tr>{["Código","Produto","Estoque disponível","Sincronizado em"].map(label=><th scope="col" key={label}>{label}</th>)}</tr></thead>
        <tbody>{result.itens.map((row,index)=><tr key={row.codigo+"-"+index}>
          <td>{row.codigo ?? "—"}</td><th scope="row">{row.descricao}</th>
          <td>{formatted(row.quantidade,qty)}{row.unidade ? " "+row.unidade : ""}</td><td>{saleDate(row.sincronizado_em)}</td>
        </tr>)}</tbody>
      </table>
    </div>}
    {(page>1 || result?.tem_proxima) && <footer aria-label="Paginação do estoque">
      <button type="button" disabled={loading || page===1} onClick={()=>setPage(value=>value-1)}>Anterior</button>
      <span>Página {page}</span>
      <button type="button" disabled={loading || !result?.tem_proxima} onClick={()=>setPage(value=>value+1)}>Próxima</button>
    </footer>}
  </section>;
}

function SaleDetails({sale, storeName}) {
  return <section className="erp-sale-detail" aria-label="Itens da venda" aria-live="polite">
    <header>
      <h4>{sale.numero ? "Venda "+sale.numero : "Venda sem número"}</h4>
      <p>{storeName} · {saleDate(sale.data)}</p>
    </header>
    <dl className="erp-sale-summary">
      <div><dt>{sale.valor_total == null ? "Soma dos itens" : "Total da venda"}</dt>
        <dd>{formatted(sale.valor_total ?? sale.soma_itens,money)}</dd></div>
      <div><dt>Itens vendidos</dt><dd>{sale.itens.length}</dd></div>
    </dl>
    <h5>Produtos</h5>
    <div className="erp-sale-table" tabIndex={0} role="region" aria-label="Produtos da venda">
      <table>
        <thead><tr>{["Produto","Qtd.","Preço unitário","Desconto","Total","Situação"].map(label=>
          <th scope="col" key={label}>{label}</th>)}</tr></thead>
        <tbody>{sale.itens.map((line,index)=><tr key={index}>
          <th scope="row">{line.descricao ?? "Produto sem descrição"}
            {line.codigo && <small>Cód. {line.codigo}</small>}</th>
          <td>{formatted(line.quantidade,qty)}{line.quantidade != null && line.unidade ? " "+line.unidade : ""}</td>
          <td>{formatted(line.preco_unitario,money)}</td><td>{formatted(line.desconto,money)}</td>
          <td>{formatted(line.valor,money)}</td><td>{line.situacao ?? "—"}</td>
        </tr>)}</tbody>
        {sale.valor_total != null && sale.soma_itens != null && <tfoot><tr>
          <th scope="row" colSpan={4}>Soma dos itens</th><td>{formatted(sale.soma_itens,money)}</td><td/>
        </tr></tfoot>}
      </table>
    </div>
  </section>;
}

function SalesList({sales, storeName}) {
  const [selected,setSelected] = useState(0);
  return <div className="erp-sales-workspace">
    <ul className="erp-sales-list" aria-label="Lista de vendas">
      {sales.map((sale,index)=><li key={index}>
        <button type="button" aria-pressed={selected===index} onClick={()=>setSelected(index)}>
          <span><strong>{sale.numero ? "Venda "+sale.numero : "Venda sem número"}</strong>
            <small>{saleDate(sale.data)}</small></span>
          <span className="erp-sale-list-value">{formatted(sale.valor_total ?? sale.soma_itens,money)}
            {sale.valor_total == null && sale.soma_itens != null && <small>Soma dos itens</small>}</span>
        </button>
      </li>)}
    </ul>
    <SaleDetails sale={sales[selected]} storeName={storeName}/>
  </div>;
}

function SalesRows({store, month, setMonth, request, apiBase}) {
  const [page, setPage] = useState(1);
  const [refresh, setRefresh] = useState(0);
  const [responseData, setResult] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const source = stores[store];
  const result = responseData?.loja_id===store && responseData?.mes===month && responseData?.pagina===page
    ? responseData : null;


  useEffect(()=>{
    if (!month) return;
    const controller = new AbortController();
    setResult(null);
    setError("");
    setLoading(true);
    const query = new URLSearchParams({loja_id:store, mes:month, pagina:String(page), visao:"vendas"});
    async function load() {
      try {
        const response = await request(apiBase+"vendas?"+query, {cache:"no-store", signal:controller.signal});
        const data = await response.json();
        if (!response.ok) {
          const message = typeof data.detail==="string" ? data.detail : "Confira o mês selecionado.";
          throw new Error(message);
        }
        if (!controller.signal.aborted) setResult(data);
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure instanceof TypeError || failure instanceof SyntaxError
          ? "O serviço de vendas não respondeu. Atualize para tentar novamente." : failure.message);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    load();
    return ()=>controller.abort();
  },[store,month,page,refresh,request,apiBase]);

  return <section aria-busy={loading} aria-label="Vendas da loja">
      <header className="erp-panel-header">
        <h3>Vendas do mês</h3>
        <RefreshButton loading={loading} refresh={()=>setRefresh(value=>value+1)}/>
      </header>
      <div className="cycle-grid">
        <label>Mês das vendas<input type="month" value={month} max={month ? currentMonth() : undefined}
          onChange={event=>{setMonth(event.target.value || currentMonth());setPage(1);}}/></label>
      </div>
      {loading && <p role="status">Carregando vendas de {source.name}…</p>}
      {error && <p role="alert">{error}</p>}
      {result?.sincronizado_em && <p>Sincronização mais recente nesta página: {saleDate(result.sincronizado_em)}</p>}
      {result?.vendas_omitidas>0 && <p>{result.vendas_omitidas} registro(s) fora do período ou com dados incompletos.</p>}
      {result?.limite_paginas && <p>Limite de páginas da consulta atingido. Ainda pode haver vendas neste mês.</p>}
      {result?.vendas?.length===0 && <p>{source.erp==="CCI" && page===1 && !result.tem_proxima && !result.limite_paginas && !result.vendas_omitidas
        ? "Nenhuma venda no período selecionado." : "Nenhuma venda exibida nesta página."}</p>}
      {result?.vendas?.length>0 && <SalesList sales={result.vendas} storeName={source.name}/>}
    {(page>1 || result?.tem_proxima) && <footer aria-label="Paginação das vendas">
      <button type="button" disabled={loading || page===1} onClick={()=>setPage(value=>value-1)}><ChevronLeft size={16}/>Anterior</button>
      <span>Página {page}</span>
      <button type="button" disabled={loading || !result?.tem_proxima} onClick={()=>setPage(value=>value+1)}>
        Próxima<ChevronRight size={16}/>
      </button>
    </footer>}
  </section>;
}

function StoreView({store, active, request, apiBase}) {
  const [section,setSection] = useState("estoque");
  const [month,setMonth] = useState("");
  const source = stores[store];
  const prefix = "erp-"+store;

  useEffect(()=>{
    setMonth(currentMonth());
  },[]);

  return <section role="tabpanel" id={"erp-lojas-panel-"+store} aria-labelledby={"erp-lojas-tab-"+store} hidden={!active}>
    {active && <>
      <p className="erp-source">ERP {source.erp} · {source.source}</p>
      <TabList label={"Consultas de "+source.name} {...{prefix}} items={sections} active={section} activate={setSection}/>
      <div role="tabpanel" id={prefix+"-panel-estoque"} aria-labelledby={prefix+"-tab-estoque"} hidden={section!=="estoque"}>
        {section==="estoque" && <Stock {...{store,request,apiBase}}/>}
      </div>
      <div role="tabpanel" id={prefix+"-panel-vendas"} aria-labelledby={prefix+"-tab-vendas"} hidden={section!=="vendas"}>
        {section==="vendas" && <SalesRows {...{store,month,setMonth,request,apiBase}}/>}
      </div>
    </>}
  </section>;
}

const browserFetch = (...args) => fetch(...args);

export default function Sales({analyzeForm, request=browserFetch, apiBase="/api/compras/v1/", allowedStores=Object.keys(stores),
  selection:controlledStore,setStore:onStoreChange,storeLocked=false}) {
  const [localStore,setLocalStore] = useState(null);
  const selection = controlledStore ?? localStore;
  const setStore = onStoreChange ?? setLocalStore;
  const items = Object.fromEntries(allowedStores.filter(id=>Object.hasOwn(storeTabs,id)).map(id=>[id,storeTabs[id]]));
  const store = Object.hasOwn(items,selection) ? selection : Object.keys(items)[0];
  if (!store) return null;

  return <>
    <article className="sales-view">
      <TabList label="Lojas" prefix="erp-lojas" items={items} active={store} activate={setStore} disabled={storeLocked}/>
      {Object.keys(items).map(id=><StoreView key={id} store={id} active={id===store} {...{request,apiBase}}/>)}
    </article>
    {analyzeForm?.(store)}
  </>;
}
