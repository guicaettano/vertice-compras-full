import { useEffect, useState } from "react";
import { Demand } from "./demand";

const defaults = { loja_id:"", janela_dias:"90", cobertura_dias:"30", seguranca_dias:"0" };

export function readPreferences() {
  try { return {...defaults,...JSON.parse(localStorage.getItem("vertice-compras-preferencias"))}; }
  catch { return defaults; }
}

function Store({stores, initial}) {
  return <label>Loja<select name="loja_id" defaultValue={initial} required>
    <option value="" disabled>Escolha a loja</option>
    {Object.entries(stores).map(([id,name])=><option key={id} value={id}>{name}</option>)}
  </select></label>;
}

function CoverageFields({preferences, allowMonthly, advanced}) {
  return <>
    <label>Período<select name="janela_dias" defaultValue={preferences.janela_dias}>
      {[30,60,90].map(days=><option key={days} value={days}>Últimos {days} dias</option>)}
      {allowMonthly && <option value="mensal">Mês específico</option>}
    </select></label>
    <label>Cobertura desejada (dias)<input name="cobertura_dias" type="number" min="1" max="365" required defaultValue={preferences.cobertura_dias}/></label>
    {advanced && <label>Estoque de segurança (dias)<input name="seguranca_dias" type="number" min="0" max="180" required defaultValue={preferences.seguranca_dias}/></label>}
  </>;
}

export function Analyze({stores, analyze, source, create, back, readPolicy, fixedStore, adaptive=false}) {
  const [preferences,setPreferences]=useState(defaults);
  const [selectedStore,setStore]=useState("");
  const store=fixedStore ?? selectedStore;
  const [policy,setPolicy]=useState(null);
  const [period,setPeriod]=useState(defaults.janela_dias);
  const [coverage,setCoverage]=useState(defaults.cobertura_dias);
  const [policyError,setPolicyError]=useState("");
  const [retry,setRetry]=useState(0);

  useEffect(()=>{
    const saved=readPreferences();
    setPreferences(saved);
    setStore(Object.hasOwn(stores,saved.loja_id) ? saved.loja_id : "");
  },[stores]);

  useEffect(()=>{
    setPolicyError("");
    if(!store) return;
    let active=true;
    readPolicy(store).then(result=>{
      if(!active) return;
      const published=result.politica?.versao>0 ? result.politica.parametros : null;
      setPeriod(adaptive ? "365" : String(published?.janela_vendas_dias ?? preferences.janela_dias));
      setCoverage(String(published?.cobertura_desejada_dias ?? preferences.cobertura_dias));
      setPolicy({store,published});
    }).catch(()=>{
      if(active) setPolicyError("Não foi possível consultar as preferências da loja.");
    });
    return ()=>{active=false;};
  },[store,preferences,readPolicy,retry]);

  const ready=!!store && policy?.store===store;
  function submit(event) {
    event.preventDefault();
    if(!ready) return;
    const payload={loja_id:store,modo:"erp_automatico"};
    if(Number(period)!==policy.published?.janela_vendas_dias) payload.janela_dias=Number(period);
    if(Number(coverage)!==policy.published?.cobertura_desejada_dias) payload.cobertura_dias=Number(coverage);
    if(!policy.published && preferences.seguranca_dias!=="0") payload.seguranca_dias=Number(preferences.seguranca_dias);
    analyze(payload);
  }

  return <>
    {source && <Demand {...{stores,source,create,back}}/>}
    <article>
      <form onSubmit={submit}>
        <div className="cycle-grid">
          {fixedStore===undefined && <label>Loja<select name="loja_id" value={store} required onChange={event=>{
            setPolicy(null);
            setPolicyError("");
            setStore(event.target.value);
          }}>
            <option value="" disabled>Escolha a loja</option>
            {Object.entries(stores).map(([id,name])=><option key={id} value={id}>{name}</option>)}
          </select></label>}
          <label>Período de vendas<select name="janela_dias" value={period} disabled={!ready}
            onChange={event=>setPeriod(event.target.value)}>
            {adaptive && <option value="365">Automático por produto (até 365 dias)</option>}
            {[30,60,90].map(days=><option key={days} value={days}>Últimos {days} dias</option>)}
          </select></label>
          <label>Dias de cobertura<input name="cobertura_dias" type="number" min="1" max="365" required
            value={coverage} disabled={!ready} onChange={event=>setCoverage(event.target.value)}/></label>
        </div>
        {adaptive && period==="365" && <p>O Vértice escolhe o período de cada peça pelo giro. A análise usa até 365 dias de histórico.</p>}
        {store && !ready && !policyError && <p role="status">Carregando preferências da loja…</p>}
        {policyError && <p role="alert">{policyError} <button type="button" onClick={()=>{
          setPolicyError("");
          setRetry(value=>value+1);
        }}>Tentar novamente</button></p>}
        <button className="go" disabled={!ready}>Analisar demanda</button>
      </form>
    </article>
  </>;
}

export function ImportList({stores, importList}) {
  const [preferences,setPreferences]=useState(defaults);
  useEffect(()=>setPreferences(readPreferences()),[]);
  return <>
    <article>
      <h2>Enviar lista de peças</h2>
      <p>Anexe um CSV ou Excel com código, descrição, unidade e quantidade. Guarde códigos com zeros iniciais como texto.</p>
      <form onSubmit={event=>{event.preventDefault();importList(new FormData(event.currentTarget));}}>
        <div className="cycle-grid"><Store key={preferences.loja_id} stores={stores} initial={preferences.loja_id}/>
          <label>Lista de necessidades<input name="arquivo" type="file" accept=".csv,.xlsx" required/></label></div>
        <button className="go">Importar lista</button>
      </form>
    </article>
  </>;
}

export function Settings({stores, result, refresh}) {
  const [preferences]=useState(readPreferences);
  const [saved,setSaved]=useState(false);
  return <article>
    <h2>Preferências de análise</h2>
    <form onSubmit={event=>{
      event.preventDefault();
      localStorage.setItem("vertice-compras-preferencias",JSON.stringify(Object.fromEntries(new FormData(event.currentTarget))));
      setSaved(true);
    }}>
      <div className="cycle-grid"><Store stores={stores} initial={preferences.loja_id}/><CoverageFields preferences={preferences} advanced/></div>
      <button>Salvar preferências neste navegador</button>
      {saved && <p role="status">Preferências salvas.</p>}
    </form>
    <h3>Integrações</h3>
    {result && <>
      {result.lojas?.map(loja=><p key={loja.id}>{loja.nome} · {loja.disponivel ? "Integração de estoque disponível" : "Integração de estoque indisponível"}</p>)}
      <p>Inteligência artificial · {result.provedor?.ia_configurada ? "Configurada no servidor" : "Modo determinístico"}</p>
      {result.avisos?.map((warning,index)=><p key={index}>{warning}</p>)}</>}
    <footer><button onClick={refresh}>Consultar estado das integrações</button>
      <a href="/compras?agentes=1">Ferramentas técnicas</a><a href="/compras?legado=1">Importação avulsa anterior</a></footer>
  </article>;
}
