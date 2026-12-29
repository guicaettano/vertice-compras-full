import { useEffect, useRef, useState } from "react";
import { Download, FileUp } from "lucide-react";
import { brl } from "./demand";

const header="cnpj;sku;descricao;unidade;embalagem;saldo;preco;frete;outros_custos;marca;referencia;validade;sku_fornecedor;ean;prazo_dias;minimo_pedido;minimo_volumes;multiplo;pagamento";
const template="data:text/csv;charset=utf-8,"+encodeURIComponent("\ufeff"+header+"\r\n");
const supplierName=(suppliers,id)=>suppliers.find(v=>v.cnpj===id)?.nome || id;
const status={elegivel:"Confirmado",bloqueada:"Incompatível",revisao:"Revisar",recusada:"Incompatível"};
const dayInBahia=new Intl.DateTimeFormat("sv-SE",{timeZone:"America/Bahia",year:"numeric",month:"2-digit",day:"2-digit"});

function Registration({register}) {
  return <details><summary>Cadastrar fornecedor</summary>
    <form onSubmit={event=>{event.preventDefault();register(Object.fromEntries(new FormData(event.currentTarget)),event.currentTarget);}}>
      <div className="cycle-grid">
        <label>Nome<input name="nome" required maxLength={150}/></label>
        <label>CNPJ<input name="cnpj" required maxLength={18}/></label>
      </div>
      <button>Salvar cadastro</button>
    </form>
  </details>;
}

export function Suppliers({c,update,register,suppliers,setStage,embedded=false}) {
  const [selected,setSelected]=useState("");
  const [supplierCount,setSupplierCount]=useState(0);
  const sources=new Map(c.fontes.map(file=>[file.cnpj,file]));
  const replacement=sources.has(selected);
  function open(event) {
    event.preventDefault();
    const data=new FormData(event.currentTarget);
    update("rodadas",{
      fornecedores_cnpj:data.getAll("cnpj"),prazo:data.get("prazo")+":00-03:00",
      condicoes:data.get("condicoes").trim() || undefined,
    },1);
  }
  function upload(event) {
    event.preventDefault();
    const data=new FormData(event.currentTarget);
    if(!data.get("motivo")?.trim()) data.delete("motivo");
    const conditions={};
    for(const name of ["frete","outros_custos","minimo_pedido","desconto","prazo_dias","pagamento","validade","observacoes"]) {
      const value=data.get(name)?.trim();
      if(value) conditions[name]=["frete","outros_custos","minimo_pedido","desconto"].includes(name)
        ? value.replace(",",".") : name==="prazo_dias" ? Number(value) : value;
      data.delete(name);
    }
    if(Object.keys(conditions).length) data.set("condicoes",JSON.stringify(conditions));
    const path=data.get("arquivo").name.toLowerCase().endsWith(".pdf") ? "pdfs" : "tabelas";
    update("/rodadas/"+c.rodada_id+"/"+path,data,1);
  }
  if(!c.rodada_id) return <article>
    <h2>Fornecedores da compra</h2>
    <Registration register={register}/>
    <form onSubmit={open} onChange={event=>setSupplierCount(new FormData(event.currentTarget).getAll("cnpj").length)}>
      <fieldset className="supplier-options"><legend>Selecione até 10 fornecedores</legend>
        {suppliers.map(supplier=><label className="cycle-check" key={supplier.cnpj}>
          <input type="checkbox" name="cnpj" value={supplier.cnpj}/>{supplier.nome} · {supplier.cnpj}
        </label>)}
        {!suppliers.length && <p>Cadastre o fornecedor da primeira cotação.</p>}
      </fieldset>
      <div className="cycle-grid">
        <label>Prazo de resposta (Bahia)<input type="datetime-local" name="prazo" required suppressHydrationWarning
          defaultValue={dayInBahia.format(Date.now()+7*24*60*60*1000)+"T17:00"}/></label>
        <label>Condições solicitadas (opcional)<input name="condicoes" maxLength={4000}/></label>
      </div>
      <button className="go" disabled={!supplierCount || supplierCount>10}>Adicionar cotações</button>
    </form>
  </article>;

  return <article>
    <header><h2>Arquivos de cotação</h2><a href={template} download="modelo-cotacao.csv"><Download size={16}/>Modelo CSV</a></header>
    {sources.size>0 && <details className="cycle-block"><summary>{sources.size} de {c.fornecedores_cnpj.length} fornecedores com arquivo</summary>
      {c.fornecedores_cnpj.map(cnpj=>{
        const file=sources.get(cnpj);
        return <div key={cnpj}>
          <strong>{supplierName(suppliers,cnpj)}</strong>{file
            ? <p><a download href={sourceUrl(c,file.id)}>{file.arquivo}</a></p>
            : <p>Aguardando cotação</p>}
          {!c.aprovada && file?.id && <details><summary>Reprocessar arquivo</summary>
            <form onSubmit={event=>{
              event.preventDefault();
              update("fontes/"+file.id+"/reprocessar",{motivo:new FormData(event.currentTarget).get("motivo")},1);
            }}>
              <label>Motivo do reprocessamento<input required name="motivo" maxLength={4000}/></label>
              <button>Reprocessar</button>
            </form>
          </details>}
        </div>;
      })}
    </details>}
    {!c.aprovada && <form onSubmit={upload}>
      <div className="cycle-grid">
        <label>Fornecedor<select name="cnpj" required value={selected} onChange={event=>setSelected(event.target.value)}>
          <option value="" disabled>Identifique o fornecedor</option>
          {c.fornecedores_cnpj.map(cnpj=><option key={cnpj} value={cnpj}>
            {supplierName(suppliers,cnpj)} · {cnpj}{sources.has(cnpj) ? " · Arquivo recebido" : ""}
          </option>)}
        </select></label>
        <label>Arquivo de cotação (PDF pesquisável, XLSX ou CSV)<input name="arquivo" type="file" accept=".csv,.xlsx,.pdf" required/></label>
        {replacement && <label>Motivo da substituição<input name="motivo" required maxLength={4000}/></label>}
      </div>
      <details><summary>Condições comerciais da cotação</summary><div className="cycle-grid">
        {[["frete","Frete (R$)"],["outros_custos","Custos adicionais (R$)"],["minimo_pedido","Pedido mínimo (R$)"],["desconto","Desconto (R$)"]]
          .map(([key,label])=><label key={key}>{label}<input name={key} inputMode="decimal" pattern="[0-9]+([,.][0-9]{1,2})?"/></label>)}
        <label>Prazo de entrega (dias)<input type="number" min="0" name="prazo_dias"/></label>
        <label>Pagamento<input name="pagamento"/></label>
        <label>Validade<input type="date" name="validade"/></label>
        <label>Observações<input name="observacoes"/></label>
      </div></details>
      <footer>
        <button className={embedded || !c.ofertas.length ? "go" : undefined}><FileUp size={15}/>{replacement?"Substituir cotação":"Importar cotação"}</button>
        {!embedded && !!sources.size && <button type="button" className="go" onClick={()=>setStage(2)}>Comparar ofertas</button>}
      </footer>
    </form>}
    {!embedded && c.aprovada && <button onClick={()=>setStage(2)}>Comparar ofertas</button>}
  </article>;
}

function sourceUrl(c,id) {
  return "/api/compras/v1/ciclos/"+c.id+"/fontes/"+id;
}

function commercialState(offer,decision) {
  if(decision?.estado==="recusada" || decision?.comparavel_comercialmente===false) return "recusada";
  return offer.status;
}

function ReviewOffer({decision,offer,row,update}) {
  const [relation,setRelation]=useState("");
  const candidates=offer.candidatos || [];
  const mayConfirm=(offer.status_original ?? offer.status)!=="bloqueada" && (!!offer.matching || candidates.length>0);
  function resolve(event) {
    event.preventDefault();
    const data=new FormData(event.currentTarget);
    const action=event.nativeEvent.submitter?.value;
    const motivo=data.get("motivo").trim();
    const payload=action==="revisar" ? {
      acao:action,identidade:relation,comparavel_comercialmente:true,autorizar_alternativa:relation==="alternativa",
      publicar_vinculo:data.has("publicar") && relation==="mesma_peca",motivo,sku_solicitado:data.get("sku_solicitado") || undefined,
    } : {acao:action,motivo};
    if(!motivo) {
      const reason=event.currentTarget.elements.namedItem("motivo");
      if(reason.value) reason.value="";
      reason.reportValidity();
      return;
    }
    if(action==="revisar" && !event.currentTarget.reportValidity()) return;
    update("/decisoes/"+decision.id+"/resolver",payload,2);
  }
  if(decision.estado!=="aberta") return <details><summary>Reabrir decisão</summary>
    <form onSubmit={resolve}>
      <label>Justificativa<input name="motivo" required maxLength={4000}/></label>
      <button value="revogar">Reabrir revisão</button>
    </form>
  </details>;

  return <form onSubmit={resolve}>
    {mayConfirm && <>
      {!!candidates.length && <label>Produto solicitado<select name="sku_solicitado" defaultValue={row?.sku || ""} required>
        <option value="" disabled>Escolha o produto</option>
        {candidates.map(candidate=><option key={candidate.sku} value={candidate.sku}>
          {candidate.sku} · {candidate.descricao}
        </option>)}
      </select></label>}
      <label>Relação entre os produtos<select value={relation} onChange={event=>setRelation(event.target.value)} required>
        <option value="" disabled>Escolha a relação</option>
        <option value="mesma_peca">Mesma peça</option>
        {(offer.alternativa_original ?? offer.alternativa)==="possivel" &&
          <option value="alternativa">Alternativa por aplicação</option>}
      </select></label>
      {relation==="mesma_peca" && <details><summary>Usar a decisão em cotações futuras</summary>
        <label className="cycle-check"><input type="checkbox" name="publicar"/>Autorizar reuso nesta loja e neste fornecedor</label>
      </details>}
      <label className="cycle-check"><input type="checkbox" required/>
        {relation==="alternativa" ? "Autorizo a alternativa nesta compra e confirmo a comparabilidade comercial." :
          "Confirmei a unidade, a embalagem e o preço."}
      </label>
    </>}
    <label>Justificativa<input name="motivo" maxLength={4000} required/></label>
    <footer>
      {mayConfirm && <button value="revisar">Confirmar oferta</button>}
      <button value="recusar" formNoValidate>Rejeitar oferta</button>
    </footer>
  </form>;
}

function OfferDetails({c,offer,row,suppliers,decision,update,close}) {
  const name=supplierName(suppliers,offer.cnpj);
  const state=commercialState(offer,decision);
  const detail=useRef(null);
  useEffect(()=>{
    detail.current?.scrollIntoView({block:"nearest"});
  },[]);
  return <aside ref={detail} className="cycle-block offer-details" aria-label="Detalhes da oferta">
    <header><h3>{name} · {status[state] || "Revisar"}</h3><button onClick={close}>Fechar detalhes</button></header>
    <dl>
      <div><dt>Produto solicitado</dt><dd>{row?.descricao || "A identificar"}{row && " · "+row.quantidade+" "+row.unidade}</dd></div>
      <div><dt>Produto ofertado</dt><dd>{offer.descricao}</dd></div>
      <div><dt>Marca</dt><dd>{offer.marca || "Não informada"}</dd></div>
      <div><dt>Referência</dt><dd>{offer.referencia || "Não informada"}</dd></div>
      <div><dt>Unidade</dt><dd>{offer.unidade || "Não informada"}</dd></div>
      <div><dt>Embalagem</dt><dd>{offer.embalagem==null ? "A confirmar" : offer.embalagem+" por volume"}</dd></div>
      <div><dt>Preço por volume</dt><dd>{brl(offer.preco)}</dd></div>
      <div><dt>Saldo</dt><dd>{offer.saldo ?? "Não informado"}</dd></div>
      <div><dt>Frete</dt><dd>{brl(offer.frete)}</dd></div>
      <div><dt>Outros custos</dt><dd>{brl(offer.outros_custos)}</dd></div>
      {offer.validade && <div><dt>Validade</dt><dd>{offer.validade}</dd></div>}
      {offer.prazo_dias!=null && <div><dt>Prazo</dt><dd>{offer.prazo_dias} dias</dd></div>}
    </dl>
    <p>{decision?.justificativa || offer.motivo}</p>
    {offer.identidade==="mesma" && <p>Mesma peça</p>}
    {offer.alternativa==="autorizada" && <p>Alternativa por aplicação autorizada</p>}
    <p>Evidência original · {offer.fonte_id ? <a download href={sourceUrl(c,offer.fonte_id)}>{offer.arquivo}</a> : offer.arquivo}
      {offer.aba && " · Aba "+offer.aba}{offer.pagina && " · Página "+offer.pagina}{offer.linha!=null && " · Linha "+offer.linha}</p>
    {!c.aprovada && decision && <ReviewOffer {...{decision,offer,row,update}}/>}
    {!c.aprovada && state==="elegivel" && row && offer.id && <form onSubmit={event=>{
      event.preventDefault();
      const data=new FormData(event.currentTarget);
      const offerId=event.nativeEvent.submitter?.value==="automatico" ? null : offer.id;
      update("selecionar",{sku:row.sku,oferta_id:offerId,motivo:data.get("motivo").trim()},2);
    }}>
      <label>Motivo da escolha<input name="motivo" required maxLength={4000}/></label>
      <footer><button>Selecionar fornecedor</button>
        {c.selecao_manual?.[row.sku] && <button value="automatico">Restaurar escolha automática</button>}
      </footer>
    </form>}
  </aside>;
}

export function Comparison({c,suppliers,update,setStage,embedded=false}) {
  const [selected,setSelected]=useState(null);
  const [query,setQuery]=useState("");
  const [filter,setFilter]=useState("todos");
  const [offset,setOffset]=useState(0);
  const [unassignedOffset,setUnassignedOffset]=useState(0);
  const waiting=c.fornecedores_cnpj.filter(id=>!c.fontes.some(file=>file.cnpj===id));
  const decisions=new Map(c.decisoes.map(decision=>[decision.id,decision]));
  const offersById=new Map(c.ofertas.map(offer=>[offer.id,offer]));
  const needs=c.linhas.filter(row=>row.quantidade>0);
  const products=new Map(needs.map(row=>[row.sku,row]));
  const planned=new Map();
  for(const order of c.cenario?.pedidos || []) {
    for(const item of order.itens) {
      if(!planned.has(item.sku)) planned.set(item.sku,[]);
      planned.get(item.sku).push(order.cnpj);
    }
  }
  const offersBySku=new Map();
  const reviewSkus=new Set();
  const unassigned=[];
  for(const offer of c.ofertas) {
    const decision=decisions.get(offer.id);
    if(!products.has(offer.sku) || (offer.candidatos?.length && decision?.estado==="aberta" && !decision.sku)) {
      if(decision?.estado==="aberta") {
        unassigned.push(offer);
        for(const candidate of offer.candidatos || []) reviewSkus.add(candidate.sku);
      }
      continue;
    }
    if(!offersBySku.has(offer.sku)) offersBySku.set(offer.sku,new Map());
    const cells=offersBySku.get(offer.sku);
    if(!cells.has(offer.cnpj)) cells.set(offer.cnpj,[]);
    cells.get(offer.cnpj).push(offer);
    if(decision?.estado==="aberta") reviewSkus.add(offer.sku);
  }
  const withinSearch=text=>text.toLocaleLowerCase("pt-BR").includes(query.trim().toLocaleLowerCase("pt-BR"));
  const needed=needs.filter(row=>withinSearch(row.sku+" "+row.descricao) &&
    (filter==="todos" || (filter==="revisar" ? reviewSkus.has(row.sku) : !offersBySku.has(row.sku))));
  const openOffer=offersById.get(selected);
  const unmatched=filter==="sem-oferta" ? [] : unassigned.filter(offer=>withinSearch(
    [offer.descricao,offer.sku_fornecedor,...(offer.candidatos || []).map(item=>item.descricao+" "+item.sku)].filter(Boolean).join(" ")));
  const price=offer=>offer.preco_normalizado ?? offer.preco;
  function recommend(event) {
    event.preventDefault();
    const motivo=new FormData(event.currentTarget).get("motivo")?.trim();
    update("cenarios",{motivo:motivo || undefined},3);
  }
  return <article>
    <header><h2>Ofertas por produto</h2>{!embedded && <button onClick={()=>setStage(1)}>Arquivos de cotação</button>}</header>
    <ul className="cycle-metrics" aria-label="Resumo da comparação">
      <li><strong>{needs.length}</strong> na demanda</li>
      <li><strong>{offersBySku.size}</strong> comparados</li>
      <li><strong>{reviewSkus.size}</strong> para revisar</li>
      <li><strong>{needs.length-offersBySku.size}</strong> sem oferta</li>
    </ul>
    <div className="cycle-grid">
      <label>Buscar produto<input type="search" value={query} onChange={event=>{
        setQuery(event.target.value);setOffset(0);setUnassignedOffset(0);
      }}/></label>
      <label>Mostrar<select value={filter} onChange={event=>{setFilter(event.target.value);setOffset(0);setUnassignedOffset(0);}}>
        <option value="todos">Todos</option><option value="revisar">Para revisar</option><option value="sem-oferta">Sem oferta</option>
      </select></label>
    </div>
    <div className="scroll quote-table" tabIndex={0} role="region" aria-label="Comparação por fornecedor">
      <table><thead><tr><th scope="col">Produto</th><th scope="col">Quantidade</th>
        {c.fornecedores_cnpj.map(id=><th key={id} scope="col">{supplierName(suppliers,id)}</th>)}
        <th scope="col">Melhor preço unitário elegível</th><th scope="col">Fornecedor selecionado</th>
      </tr></thead><tbody>{needed.slice(offset,offset+50).map(row=>{
        const cells=offersBySku.get(row.sku);
        const eligible=Array.from(cells?.values() || []).flat().filter(offer=>
          commercialState(offer,decisions.get(offer.id))==="elegivel" && price(offer)!=null &&
          offer.frete!=null && offer.outros_custos!=null);
        const cheapest=eligible.reduce((best,offer)=>!best || Number(price(offer))<Number(price(best)) ? offer : best,null);
        const manual=offersById.get(c.selecao_manual?.[row.sku]?.oferta_id)?.cnpj;
        const chosen=manual ? [manual] : planned.get(row.sku) || [];
        return <tr key={row.sku}><th scope="row">{row.descricao}<p>{row.sku}</p></th>
          <td>{row.quantidade} {row.unidade}</td>
          {c.fornecedores_cnpj.map(id=><td key={id}>
            {cells?.get(id)?.map(offer=>{
              const state=commercialState(offer,decisions.get(offer.id));
              const best=eligible.includes(offer) && Number(price(offer))===Number(price(cheapest));
              return <button className={"quote-cell"+(best ? " best-offer" : "")} key={offer.id}
                aria-pressed={selected===offer.id} onClick={()=>setSelected(selected===offer.id ? null : offer.id)}>
                <strong>{brl(offer.preco)}</strong><span>{status[state] || "Revisar"}</span>
                {state==="elegivel" && (offer.frete==null || offer.outros_custos==null) && <span>Custos a confirmar</span>}
              </button>;
            }) || <span>Sem oferta</span>}
          </td>)}
          <td>{cheapest ? <strong className="quote-best">{brl(price(cheapest))}</strong> : "—"}</td>
          <td>{chosen.length ? chosen.map(cnpj=>supplierName(suppliers,cnpj)).join(" · ") : "—"}{manual && <p>Escolha manual</p>}</td>
        </tr>;
      })}</tbody></table>
      {!needed.length && <p>Nenhum produto neste filtro.</p>}
    </div>
    {needed.length>50 && <footer><button disabled={offset===0} onClick={()=>setOffset(offset-50)}>Anterior</button>
      <span>{offset+1}–{Math.min(offset+50,needed.length)} de {needed.length}</span>
      <button disabled={offset+50>=needed.length} onClick={()=>setOffset(offset+50)}>Próxima</button>
    </footer>}
    {unmatched.length>0 && <details className="cycle-block" open={filter==="revisar" || undefined}>
      <summary>{unmatched.length} ofertas sem associação confirmada</summary>
      {unmatched.slice(unassignedOffset,unassignedOffset+30).map(offer=><p key={offer.id}>
        <button onClick={()=>setSelected(offer.id)}>{offer.descricao} · {supplierName(suppliers,offer.cnpj)}</button>
      </p>)}
      {unmatched.length>30 && <footer><button disabled={unassignedOffset===0} onClick={()=>setUnassignedOffset(unassignedOffset-30)}>Anteriores</button>
        <button disabled={unassignedOffset+30>=unmatched.length} onClick={()=>setUnassignedOffset(unassignedOffset+30)}>Próximas</button></footer>}
    </details>}
    {openOffer && <OfferDetails key={openOffer.id} {...{c,suppliers,update}} offer={openOffer} row={products.get(openOffer.sku)}
      decision={decisions.get(openOffer.id)} close={()=>setSelected(null)}/>}
    {!embedded && (c.cenario ? <button className="go" onClick={()=>setStage(3)}>{c.aprovada ? "Ver resultado" : "Ver recomendação"}</button> :
      !c.aprovada && <form onSubmit={recommend}>
        {!!waiting.length && <label>Motivo para seguir sem todas as cotações<input name="motivo" required maxLength={4000}/></label>}
        <button className="go" disabled={!c.ofertas.length}>Ver recomendação</button>
      </form>)}
  </article>;
}

function ApprovalForm({approve}) {
  function submit(event) {
    event.preventDefault();
    const data=new FormData(event.currentTarget);
    approve({nota:data.get("nota").trim(),condicoes_aprovadas:data.get("condicoes").trim(),
      condicoes_conferidas:data.has("conferidas"),ciente_das_pendencias:data.has("pendencias")});
  }
  return <form onSubmit={submit}>
    <div className="cycle-grid">
      <label>Registro da aprovação<input name="nota" required maxLength={4000}/></label>
      <label>Condições comerciais conferidas<input name="condicoes" required maxLength={4000}/></label>
    </div>
    <label className="cycle-check"><input type="checkbox" name="conferidas" required/>Conferi valores, prazos e quantidades.</label>
    <label className="cycle-check"><input type="checkbox" name="pendencias" required/>Conferi as pendências e autorizo os pedidos listados.</label>
    <footer><button className="go">Aprovar e exportar</button></footer>
  </form>;
}

export function Approval({c,suppliers,event,setStage,approve}) {
  const scenario=c.cenario;
  const files="/api/compras/v1/propostas/"+c.proposta_id+"/arquivos/";
  const blocked=!!scenario.bloqueios?.length || !scenario.pedidos.length || scenario.total==null;
  const missing=scenario.faltas || [];
  const productBySku=new Map(c.linhas.map(row=>[row.sku,row]));
  const items=new Set(scenario.pedidos.flatMap(order=>order.itens.map(item=>item.sku)));
  const savings=scenario.economia_estimada;
  return <article>
    <header><h2>{c.aprovada ? "Compra aprovada" : "Resultado da compra"}</h2>
      <button onClick={()=>setStage(2)}>Voltar à comparação</button></header>
    <ul className="cycle-metrics" aria-label="Resumo da compra">
      <li><strong>{scenario.total==null ? "Pendente" : brl(scenario.total)}</strong> total selecionado</li>
      <li><strong>{items.size}</strong> produtos selecionados</li>
      <li><strong>{missing.length}</strong> produtos pendentes</li>
      <li><strong>{scenario.pedidos.length}</strong> fornecedores escolhidos</li>
    </ul>
    {scenario.total==null && <p>Subtotal conhecido {brl(scenario.conhecido)}. Há custos pendentes.</p>}
    {savings && <p>{Number(savings.valor)<0 ? "Acréscimo estimado" : "Economia estimada"} {brl(Math.abs(Number(savings.valor)))} em {savings.itens_comparados} itens comparáveis.</p>}
    {c.sobreposicoes?.map(overlap=><p className="warning" key={overlap.ciclo_id}>Há outra compra em aberto para {overlap.skus.join(", ")}.</p>)}
    {scenario.bloqueios?.map((reason,index)=><p className="warning" key={index}>{reason}</p>)}
    {scenario.pedidos.map(order=><div className="supplier-result" key={order.cnpj}>
      <details><summary>{supplierName(suppliers,order.cnpj)} · {order.itens.length} itens · {order.total!=null || scenario.total!=null
        ? brl(order.total ?? order.subtotal) : "total pendente"}</summary>
        <p>Frete {brl(order.frete)} · Outros custos {brl(order.outros_custos)}{order.desconto!=null && " · Desconto "+brl(order.desconto)}</p>
        <div className="scroll" tabIndex={0} role="region" aria-label={"Itens de "+supplierName(suppliers,order.cnpj)}>
          <table><thead><tr>{["Produto","Quantidade","Embalagem","Preço","Subtotal"].map(label=><th scope="col" key={label}>{label}</th>)}</tr></thead>
            <tbody>{order.itens.map(item=><tr key={item.sku}>
              <th scope="row">{item.descricao || productBySku.get(item.sku)?.descricao}</th>
              <td>{item.quantidade} {item.unidade || productBySku.get(item.sku)?.unidade}</td>
              <td>{item.embalagem ?? "—"}</td><td>{brl(item.preco)}</td><td>{brl(item.subtotal)}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </details>
      {c.aprovada && <a download href={files+order.cnpj}><Download size={16}/>Exportar planilha</a>}
    </div>)}
    {!!missing.length && <details className="cycle-block"><summary>Produtos pendentes</summary>
      {missing.map((item,index)=><p key={index}>{item.descricao || productBySku.get(item.sku)?.descricao || item.sku} · {item.quantidade} · {item.motivo}</p>)}
    </details>}
    {c.aprovada ? <>
      <footer><a download href={files+"todos"}><Download size={16}/>Exportar pedidos (ZIP)</a></footer>
      {c.status==="aprovada" && <details><summary>Invalidar aprovação</summary>
        <form onSubmit={e=>{
          e.preventDefault();event({tipo:"invalidar_aprovacao",nota:new FormData(e.currentTarget).get("motivo")});
        }}>
          <label>Justificativa<input name="motivo" required maxLength={4000}/></label>
          <button>Invalidar aprovação</button>
        </form>
      </details>}
    </> : blocked ? <p className="warning">Confira os valores e as pendências antes de aprovar.</p> : <ApprovalForm approve={approve}/>}
  </article>;
}
