import { useEffect, useMemo, useRef, useState } from "react";
import { Download, Plus, Trash2 } from "lucide-react";
import { readPurchaseExplanations, savePurchaseExplanations, validExplanations } from "@/lib/purchase-explanations-cache.mjs";

const format=new Intl.NumberFormat("pt-BR",{currency:"BRL",style:"currency"});
export function brl(value) {
  return value==null ? "Sem preço" : format.format(value);
}

function optional(row) {
  const data={};
  for(const key of ["marca","referencia","ean","custo_referencia"]) {
    if(row[key]!=null && String(row[key]).trim()) data[key]=String(row[key]).trim();
  }
  if(data.custo_referencia) data.custo_referencia=data.custo_referencia.replace(",",".");
  return data;
}

function imported(source) {
  return source.items.map(row=>({
    sku:row.sku,descricao:row.descricao,unidade:row.unidade,saldo:row.estoque_atual,
    alvo:row.estoque_alvo,quantidade:row.quantidade,...optional(row),
    origem:[source.origin?.nome,source.origin?.mes || source.origin?.calculated_at,row.arquivo,
      row.planilha,"linha "+row.linha].filter(Boolean).join(" · "),
  }));
}

function amounts(name,label,value,min=0) {
  return <label key={name}>{label}<input name={name} type="number" required min={min} defaultValue={value}/></label>;
}

function priceInput(name,label) {
  return <label>{label}<input name={name} type="text" inputMode="decimal" placeholder="Opcional"
    pattern="[0-9]+([,.][0-9]{1,2})?" title="Use reais e centavos sem separador de milhar"/></label>;
}

export function Demand({stores,source,create,back}) {
  const [rows,setRows]=useState(["1"]);
  const mode=!source ? "manual" : source.monthly ? "mensal" : source.origin ? "erp" : "arquivo";
  const incompatible=source?.items.some(item=>item.quantidade_por_embalagem && Number(item.quantidade_por_embalagem)!==1);
  function submit(e) {
    e.preventDefault();
    const input=new FormData(e.currentTarget);
    const linhas=source ? imported(source) : rows.map(id=>{
      const read=key=>input.get(id+"-"+key).trim();
      return {sku:read("sku"),descricao:read("descricao"),unidade:read("unidade"),saldo:Number(read("saldo")),
        alvo:Number(read("alvo")),origem:read("origem"),...optional({
          marca:read("marca"),referencia:read("referencia"),ean:read("ean"),custo_referencia:read("custo"),
        })};
    });
    const orcamento=input.get("orcamento").trim().replace(",",".") || undefined;
    create({loja_id:input.get("loja"),modo:mode,linhas,orcamento});
  }
  return <article><small>DEMANDA · {mode.toUpperCase()}</small>
    <h2>{source ? "Salvar requisição de compra" : "Nova compra"}</h2>
    <form onSubmit={submit}>
      <div className="cycle-grid">
        <label>Loja<select required name="loja" defaultValue={source?.origin?.loja || ""}>
          <option value="" disabled>Escolha a loja</option>
          {Object.entries(stores).filter(([id])=>!source?.origin?.loja || id===source.origin.loja)
            .map(([id,label])=><option value={id} key={id}>{label}</option>)}
        </select></label>
        {priceInput("orcamento","Orçamento em reais")}
      </div>
      {source ? <>
        <p>{source.items.length} itens · {source.origin?.nome || source.items[0].arquivo} {source.origin?.mes || source.origin?.calculated_at}</p>
        {source.partial && <label className="cycle-check"><input type="checkbox" required/>Revisei os avisos da leitura parcial no plano de compras.</label>}
        {incompatible && <p className="warning">Há volumes com várias unidades. Confira a conversão para unidade base e ajuste o arquivo antes de salvar.</p>}
      </> : <>
        <p>Use o saldo disponível e o estoque-alvo de cada peça. Para carregar uma planilha ou consultar o ERP, <button type="button" onClick={back}>volte ao plano de compras</button>.</p>
        {rows.map((id,index)=><div className="cycle-block" key={id}>
          <header><strong>Peça {index+1}</strong>
            {rows.length>1 && <button type="button" onClick={()=>setRows(rows.filter(v=>v!==id))}><Trash2 size={15}/>Remover</button>}
          </header>
          <div className="cycle-grid">
            <label>SKU<input required name={id+"-sku"} placeholder="0001" pattern="[^/]+"/></label>
            <label>Descrição<input required name={id+"-descricao"} placeholder="Peça e posição"/></label>
            <label>Unidade<input required name={id+"-unidade"} placeholder="UN"/></label>
            {amounts(id+"-saldo","Saldo disponível")}
            {amounts(id+"-alvo","Estoque-alvo")}
            <label>Marca<input name={id+"-marca"}/></label>
            <label>Referência<input name={id+"-referencia"}/></label>
            <label>EAN<input name={id+"-ean"}/></label>
            {priceInput(id+"-custo","Custo de referência (R$)")}
            <label>Origem e justificativa<input required name={id+"-origem"} maxLength={300}/></label>
          </div>
        </div>)}
        <button type="button" onClick={()=>setRows([...rows,crypto.randomUUID()])}><Plus size={15}/>Outra peça</button>
      </>}
      <footer><button className="go" disabled={incompatible}>Criar compra e revisar lista</button></footer>
    </form>
  </article>;
}

const productPageSize=50;

function suggestionEvidence(line, mode) {
  const source=line.evidencia_plano ? "plano_estoque" : line.resultado_cobertura ? "calculo_cobertura" :
    mode==="arquivo" ? "importada" : line.origem?.startsWith("manual") ? "manual" : "indefinida";
  const calculated=source==="plano_estoque" || source==="calculo_cobertura";
  return {
    origem:source,
    quantidade_atual:line.quantidade,
    ...(calculated && {
      situacao:line.situacao,
      vendas_periodo:line.vendas_periodo,
      saldo:line.saldo,
      dias_cobertura:line.dias_cobertura,
      alvo:line.alvo,
      entrada_elegivel:line.entrada_elegivel,
      quantidade_sugerida:line.quantidade_sugerida,
    }),
    requer_revisao:!!(line.bloqueio_plano || line.unidade_demanda_nao_validada ||
      line.situacao==="dados_insuficientes"),
  };
}

function categories(lines, field) {
  return Array.from(new Set(lines.map(line=>line[field]).filter(Boolean))).sort((a,b)=>a.localeCompare(b,"pt-BR"));
}

export function Review({c,update,openQuotes,draftPending}) {
  const unidentifiedSales=c.proveniencia?.vendas_sem_produto_identificado ?? 0;
  const preliminary=unidentifiedSales>0;
  const editable=!c.reposicao_id && !preliminary;
  const [query,setQuery]=useState("");
  const [scope,setScope]=useState(preliminary && !c.linhas.some(line=>line.quantidade>0) ? "pendencias" : "compra");
  const [category,setCategory]=useState("");
  const [brand,setBrand]=useState("");
  const [offset,setOffset]=useState(0);
  const [selectedSku,setSelected]=useState(null);
  const [draft,setDraft]=useState({});
  const [reason,setReason]=useState("");
  const [draftVersion,setDraftVersion]=useState(c.versao);
  const [explanationState,setExplanationState]=useState(null);
  const [orderState,setOrderState]=useState(null);
  const explainingRequest=useRef(null);
  const changes=draftVersion===c.versao ? draft : {};
  const findText=query.trim().toLocaleLowerCase("pt-BR");
  const rankedLines=useMemo(()=>[...c.linhas].sort((a,b)=>{
    const salesA=a.vendas_periodo ?? -Infinity;
    const salesB=b.vendas_periodo ?? -Infinity;
    return salesB-salesA || a.prioridade-b.prioridade || a.descricao.localeCompare(b.descricao,"pt-BR");
  }),[c.linhas]);
  const needs=rankedLines.filter(line=>line.quantidade>0);
  const top=needs.slice(0,productPageSize);
  const topSkus=new Map(top.map((line,index)=>[line.sku,index]));
  const evidence=top.map(line=>suggestionEvidence(line,c.modo));
  const listRevision=JSON.stringify([c.versao,[...topSkus.keys()],evidence]);
  const explanation=explanationState?.revision===listRevision ? explanationState : null;
  useEffect(()=>{
    const cached=readPurchaseExplanations(c.id,listRevision,top.length);
    if(cached) setExplanationState({revision:listRevision,messages:cached});
    return ()=>explainingRequest.current?.abort();
  },[c.id,listRevision,top.length]);
  const order=orderState?.version===c.versao ? orderState : null;
  const needsUnit=needs.some(line=>line.unidade_demanda_nao_validada);
  const pending=c.linhas.filter(line=>line.situacao==="dados_insuficientes");
  const lines=rankedLines.filter(line=>
    (scope==="todos" || (scope==="compra" ? line.quantidade>0 : line.situacao==="dados_insuficientes")) &&
    (!category || line.categoria===category) && (!brand || line.marca===brand) &&
    [line.sku,line.descricao,line.marca,line.categoria].some(value=>value?.toLocaleLowerCase("pt-BR").includes(findText)));
  const selected=c.linhas.find(line=>line.sku===selectedSku);
  const detail=useRef(null);
  useEffect(()=>{
    detail.current?.scrollIntoView({block:"nearest"});
  },[selectedSku]);
  const categoryOptions=categories(c.linhas,"categoria");
  const brandOptions=categories(c.linhas,"marca");
  const rowBySku=new Map(c.linhas.map(line=>[line.sku,line]));
  const adjustments=Object.entries(changes).filter(([sku,value])=>value!==String(rowBySku.get(sku)?.quantidade));
  useEffect(()=>{
    if(draftPending) draftPending.current=adjustments.length>0;
    return ()=>{if(draftPending) draftPending.current=false;};
  },[draftPending,adjustments.length]);
  const transit=c.linhas.find(line=>line.resultado_cobertura?.aviso_transito)?.resultado_cobertura.aviso_transito;
  const start=offset>=lines.length ? Math.max(0,Math.floor((lines.length-1)/productPageSize)*productPageSize) : offset;

  async function generateExplanations() {
    const cached=readPurchaseExplanations(c.id,listRevision,top.length);
    if(cached) {
      setExplanationState({revision:listRevision,messages:cached});
      return;
    }
    if(explainingRequest.current && !explainingRequest.current.signal.aborted) return;
    const request=new AbortController();
    explainingRequest.current=request;
    setExplanationState({revision:listRevision,pending:true});
    try {
      const response=await fetch("/api/compras/explicacoes",{
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body:JSON.stringify(evidence),
        signal:request.signal,
      });
      const result=await response.json();
      if(!response.ok) throw new Error(result.detail || "Não foi possível gerar as explicações.");
      if(!validExplanations(result.explicacoes,top.length)) {
        throw new Error("As explicações recebidas estão incompletas. Tente novamente.");
      }
      if(!request.signal.aborted) {
        savePurchaseExplanations(c.id,listRevision,result.explicacoes);
        setExplanationState({revision:listRevision,messages:result.explicacoes});
      }
    } catch(error) {
      if(!request.signal.aborted) setExplanationState({revision:listRevision,error:error.message});
    } finally {
      if(explainingRequest.current===request) explainingRequest.current=null;
    }
  }

  async function downloadOrder() {
    setOrderState({version:c.versao,pending:true});
    try {
      const response=await fetch("/api/compras/v1/ciclos/"+c.id+"/arquivos/pedido");
      if(!response.ok) {
        const result=await response.json().catch(()=>({}));
        throw new Error(result.detail || "Não foi possível gerar o pedido.");
      }
      const pdf=await response.blob();
      if(pdf.type!=="application/pdf") throw new Error("O servidor não retornou um PDF.");
      const url=URL.createObjectURL(pdf);
      const link=document.createElement("a");
      link.href=url;
      link.download=`pedido-${c.id}-${c.versao}.pdf`;
      link.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
      setOrderState({version:c.versao});
    } catch(error) {
      setOrderState({version:c.versao,error:error.message});
    }
  }

  function changeQuantity(sku,value) {
    setDraftVersion(c.versao);
    setDraft({...changes,[sku]:value});
  }

  function save(event) {
    event.preventDefault();
    if(!adjustments.length) return;
    update("linhas/ajustar",{motivo:reason.trim() || "Ajuste das quantidades pelo comprador",
      linhas:adjustments.map(([sku,value])=>({sku,quantidade:Number(value),excluida:Number(value)===0}))},0);
  }

  return <article>
    {preliminary && <div className="warning" role="status">
      <strong>Lista preliminar</strong>
      <p>{unidentifiedSales} {unidentifiedSales===1 ? "venda está sem produto identificado" : "vendas estão sem produto identificado"} no período. As sugestões usam as vendas identificadas. Corrija os registros no ERP e analise novamente para liberar a exportação e a cotação.</p>
    </div>}
    <ul className="cycle-metrics" aria-label="Resumo da demanda">
      <li><strong>{needs.length}</strong> para comprar</li>
      <li><strong>{c.linhas.filter(line=>line.situacao==="em_ruptura").length}</strong> em ruptura</li>
      <li><strong>{pending.length}</strong> com dados pendentes</li>
    </ul>
    {!needs.length && <p>Nenhuma quantidade pronta para cotação.</p>}
    {!preliminary && needsUnit && <p className="warning">As quantidades estão disponíveis para planejamento. Confirme a unidade dos itens selecionados no ERP antes de cotar.</p>}
    {transit && <p className="warning">{transit}</p>}
    {c.avisos?.length>0 && <details><summary>Avisos da análise</summary>
      {c.avisos.map((warning,index)=><p className="warning" key={index}>{warning}</p>)}
    </details>}
    <div className="cycle-grid">
      <label>Buscar produto<input type="search" value={query} onChange={event=>{setQuery(event.target.value);setOffset(0);}}/></label>
      <label>Mostrar<select value={scope} onChange={event=>{setScope(event.target.value);setOffset(0);}}>
        <option value="compra">Para comprar</option>
        <option value="pendencias">Dados pendentes</option>
        <option value="todos">Todos os produtos</option>
      </select></label>
      {categoryOptions.length>0 && <label>Categoria<select value={category} onChange={event=>{setCategory(event.target.value);setOffset(0);}}>
        <option value="">Todas</option>{categoryOptions.map(option=><option key={option}>{option}</option>)}
      </select></label>}
      {brandOptions.length>0 && <label>Marca<select value={brand} onChange={event=>{setBrand(event.target.value);setOffset(0);}}>
        <option value="">Todas</option>{brandOptions.map(option=><option key={option}>{option}</option>)}
      </select></label>}
    </div>
    {top.length>0 && <>
      <footer>
        {!preliminary && <button type="button" disabled={needsUnit || !!adjustments.length || order?.pending} onClick={downloadOrder}>
          <Download size={16}/>{order?.pending ? "Gerando pedido…" : "Gerar pedido (PDF)"}
        </button>}
        <button type="button" disabled={explanation?.pending || !!explanation?.messages} onClick={generateExplanations}>
          {explanation?.pending ? "Gerando explicações com Gemini…" : explanation?.messages
            ? "Explicações do Gemini salvas" : `Gerar explicações com Gemini (${top.length} ${top.length===1 ? "item" : "itens"})`}
        </button>
      </footer>
      <div role="status">
        {order?.error && <p className="warning">{order.error}</p>}
        {explanation?.error && <p className="warning">{explanation.error}</p>}
      </div>
    </>}
    <form onSubmit={save}>
      <div className="scroll" tabIndex={0} role="region" aria-label="Produtos da demanda">
        <table><thead><tr>{editable && <th scope="col">Seleção</th>}
          {["Código","Produto","Vendas do período","Estoque disponível","Cobertura","Quantidade a comprar"].map(label=><th key={label} scope="col">{label}</th>)}
        </tr></thead><tbody>{lines.slice(start,start+productPageSize).map(line=>{
          const quantity=changes[line.sku] ?? String(line.quantidade);
          const locked=!editable || line.bloqueio_plano;
          return <tr key={line.sku}>
            {editable && <td><input type="checkbox" aria-label={"Comprar "+line.sku} checked={Number(quantity)>0}
              disabled={locked} onChange={event=>changeQuantity(line.sku,event.target.checked
                ? String(line.quantidade || line.quantidade_antes_exclusao || line.quantidade_sugerida || 1) : "0")}/></td>}
            <td>{line.sku}</td>
            <th scope="row"><button className="product-button" type="button" aria-pressed={selectedSku===line.sku}
              onClick={()=>setSelected(selectedSku===line.sku ? null : line.sku)}>{line.descricao}</button>
              {(line.marca || line.categoria) && <p>{[line.marca,line.categoria].filter(Boolean).join(" · ")}</p>}
              {topSkus.has(line.sku) && (explanation?.messages
                ? <p><strong>Gemini</strong> · {explanation.messages[topSkus.get(line.sku)]}</p>
                : <p>{line.motivo_sugestao}</p>)}</th>
            <td>{line.vendas_periodo ?? "—"}</td>
            <td>{line.evidencia_plano ? line.evidencia_plano.saldo_catalogo ?? "—" : line.saldo}</td>
            <td>{line.dias_cobertura==null ? "—" : line.dias_cobertura+" dias"}</td>
            <td>{locked ? <strong>{quantity}</strong> : <input type="number" className="purchase-quantity" min="0"
              max="999999999999" step="1" required value={quantity} aria-label={"Quantidade a comprar de "+line.sku}
              onChange={event=>changeQuantity(line.sku,event.target.value)}/>} {line.unidade!=="?" && line.unidade}</td>
          </tr>;
        })}</tbody></table>
        {!lines.length && <p>Nenhum produto encontrado.</p>}
      </div>
      {lines.length>productPageSize && <footer>
        <button type="button" disabled={start===0} onClick={()=>setOffset(start-productPageSize)}>Anterior</button>
        <span>{start+1}–{Math.min(start+productPageSize,lines.length)} de {lines.length}</span>
        <button type="button" disabled={start+productPageSize>=lines.length} onClick={()=>setOffset(start+productPageSize)}>Próxima</button>
      </footer>}
      {adjustments.length>0 && <footer>
        <label>Justificativa do ajuste (opcional)<input maxLength={4000} value={reason} onChange={event=>setReason(event.target.value)}/></label>
        <button disabled={adjustments.some(([,value])=>value==="" || !Number.isSafeInteger(Number(value)) || Number(value)<0 || Number(value)>999999999999)}>Salvar quantidades</button>
      </footer>}
    </form>
    {selected && <aside ref={detail} className="cycle-block" aria-label="Justificativa da quantidade">
      <header><h3>{selected.descricao}</h3><button onClick={()=>setSelected(null)}>Fechar detalhes</button></header>
      <p>{selected.motivo_sugestao}</p>
      {selected.evidencia_plano ? <p>Sugestão original de {selected.evidencia_plano.suggestedQuantity} · Estoque utilizado no cálculo {selected.evidencia_plano.stock ?? "—"}</p> :
        selected.resultado_cobertura && <p>Estoque-alvo {selected.alvo} · Entrada considerada {selected.entrada_elegivel} · Sugestão {selected.quantidade_sugerida} {selected.unidade}</p>}
      {selected.resultado_cobertura?.avisos?.map((warning,index)=><p className="warning" key={index}>{warning}</p>)}
      {selected.motivo && <p>Último ajuste · {selected.motivo}</p>}
      {selected.bloqueio_plano && <p className="warning">Confira os dados no ERP e rode uma nova análise para cotar este produto.</p>}
    </aside>}
    {!preliminary && <footer>
      {needs.length>0 && !adjustments.length && <a download href={"/api/compras/v1/ciclos/"+c.id+"/arquivos/"+(needsUnit ? "interna" : "cotacao")}>
        {needsUnit ? "Exportar lista interna" : "Exportar lista"}</a>}
      <button className="go" disabled={!needs.length || !!adjustments.length || needsUnit}
        onClick={openQuotes}>Ir para comparação</button>
    </footer>}
  </article>;
}

export function Simulator({simulate,stores,create}) {
  const [result,setResult]=useState(null);
  const [simulation,setSimulation]=useState(null);
  function submit(e) {
    e.preventDefault();
    const input=new FormData(e.currentTarget);
    const n=key=>Number(input.get(key));
    const leitura={
      sku:input.get("sku"),unidade:input.get("unidade"),data_corte:input.get("corte"),
      saldo:n("saldo"),reservas:n("reservas"),
      entradas:n("entrada") ? [{id:"simulacao",dia:n("dia"),pendente:n("entrada"),confirmada:true}] : [],
      janelas:[{dias:n("dias"),vendas:n("vendas"),devolucoes:n("devolucoes"),dias_observados:n("observados")}],
    };
    const politica={janela_base_dias:n("dias"),prazo_dias:n("prazo"),cobertura_dias:n("cobertura"),seguranca_dias:n("seguranca")};
    setResult(null);
    setSimulation({leitura,politica});
    simulate({leitura,politica},setResult);
  }
  return <article><details>
    <summary>Simular cobertura de estoque</summary>
    <p>Os valores iniciais são fictícios. O cálculo não grava compra ou política. Para criar uma compra, substitua o exemplo pela leitura da loja.</p>
    <form onSubmit={submit} onChange={()=>setResult(null)}>
      <div className="cycle-grid">
        <label>SKU<input name="sku" defaultValue="0001" required/></label>
        <label>Unidade<input name="unidade" defaultValue="UN" required/></label>
        <label>Data da leitura<input type="date" name="corte" required defaultValue={new Intl.DateTimeFormat("sv-SE",{timeZone:"America/Bahia"}).format(new Date())}/></label>
        {amounts("saldo","Saldo físico",14)}{amounts("reservas","Reservas",2)}
        <label>Janela em dias<select name="dias"><option>30</option><option>60</option><option>90</option></select></label>
        {amounts("observados","Dias observados",30)}
        {amounts("vendas","Unidades vendidas",60)}{amounts("devolucoes","Devoluções",0)}
        {amounts("entrada","Entrada confirmada",10)}{amounts("dia","Chegada em dias",4)}
        {amounts("prazo","Prazo em dias",5)}{amounts("cobertura","Dias após entrega",20,1)}
        {amounts("seguranca","Dias de segurança",3)}
      </div>
      <button>Calcular necessidade</button>
    </form>
    {result && <div aria-live="polite">
      <h3>{result.necessidade==null?"Dados insuficientes":"Repor "+result.necessidade+" unidades"}</h3>
      <p>Consumo diário {result.taxa ?? "indefinido"} · Cobertura atual {result.cobertura_atual ?? "indefinida"} · Alvo {result.alvo} · Saldo disponível {result.disponivel} · Entrada considerada {result.entrada_elegivel}</p>
      {result.risco && <p className="warning">Risco de falta em {result.risco.data} · {result.risco.quantidade} unidades.</p>}
      {[...result.avisos,...result.pendencias].map((v,i)=><p className="warning" key={i}>{v}</p>)}
      {result.estado==="calculada" && result.disponivel>=0 && <details className="cycle-block">
        <summary>Usar leitura conferida em uma compra</summary>
        <form onSubmit={e=>{
          e.preventDefault();
          const data=Object.fromEntries(new FormData(e.currentTarget));
          create({modo:"cobertura",loja_id:data.loja,orcamento:data.orcamento.replace(",",".") || undefined,
            linhas:[{sku:result.sku,unidade:result.unidade,descricao:data.descricao,origem:"Cobertura · "+simulation.leitura.data_corte,
              alvo:result.alvo,saldo:result.disponivel,entrada_elegivel:result.entrada_elegivel,simulacao:simulation,...optional(data)}]});
        }}>
          <div className="cycle-grid">
            <label>Loja<select required name="loja" defaultValue="">
              <option value="" disabled>Escolha a loja</option>
              {Object.entries(stores).map(([id,label])=><option value={id} key={id}>{label}</option>)}
            </select></label>
            <label>Descrição<input name="descricao" required/></label>
            <label>Marca<input name="marca"/></label>
            <label>Referência<input name="referencia"/></label>
            <label>EAN<input name="ean"/></label>
            {priceInput("orcamento","Orçamento em reais")}
          </div>
          <label className="cycle-check"><input type="checkbox" required/>Conferi a leitura da loja e substituí os dados de exemplo.</label>
          <button>Criar compra por cobertura</button>
        </form>
      </details>}
    </div>}
  </details></article>;
}
