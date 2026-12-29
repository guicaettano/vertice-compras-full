"use client";

import { useEffect, useRef, useState } from "react";
import CountUp from "@/components/CountUp";
import GridMotion from "@/components/GridMotion";
import {
  ArrowDownToLine, ArrowDownUp, ArrowLeft, ArrowRight, ArrowUpRight, Check, ChevronRight,
  CircleAlert, ClipboardList, Clock3, FileSpreadsheet, Inbox, Layers3,
  Link2, ListFilter, Package, Plus, Search, Settings2, UploadCloud, X,
} from "lucide-react";
import { example } from "@/lib/exemplo";
import { faixaCandidatos, requisitosOferta } from "@/lib/ofertas";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

const catalogTiles = [
  "/estoque-motopecas.webp", <Package size={34}/>, <Layers3 size={34}/>,
  "/estoque-motopecas.webp", <ClipboardList size={34}/>, <FileSpreadsheet size={34}/>,
];

const money = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });
const format = value => value != null ? money.format(value) : "—";
const formatRange = range => range.minimum === range.maximum ? format(range.minimum) : `${format(range.minimum)} a ${format(range.maximum)}`;
const isRunning = job => ["running", "login"].includes(job.status);

async function api(url, init) {
  const resposta = await fetch(url, { ...init, cache: "no-store" });
  const payload = await resposta.json();
  if (!resposta.ok) throw new Error(payload.error || "Não foi possível concluir a operação.");
  return payload;
}

function badge(row, decisions) {
  const decision = decisions[row.line]?.label;
  if (decision === "Aprovado") return { text: decision, tone: "success", group: "ready" };
  if (decision === "Dispensado") return { text: decision, tone: "neutral", group: "closed" };
  if (row.status === "Cotado") return { text: "Oferta encontrada", tone: "success", group: "ready" };
  if (row.status === "Saldo insuficiente") return { text: "Indisponível", tone: "neutral", group: "review" };
  const text = row.status === "Revisar disponibilidade" ? "Revisar estoque"
    : row.status === "Revisar candidatos" && faixaCandidatos(row) ? "Revisar aplicação"
    : row.status.startsWith("Falha") ? "Falha na busca" : row.status;
  return { text, tone: "warning", group: "review" };
}

function Pill({ value }) {
  return <Badge variant={value.tone}><span className="size-1.5 rounded-full bg-current" aria-hidden="true"/>{value.text}</Badge>;
}

function Dialog({ children, onClose, side, label }) {
  const ref = useRef(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return (
    <dialog ref={ref} className={side ? "drawer" : "modal"} aria-label={label}
      onCancel={e => { e.preventDefault(); onClose(); }} onClick={e => { if (e.target === ref.current) onClose(); }}>
      <div className="dialog-content">{children}</div>
    </dialog>
  );
}

function ImportDialog({ onClose, onImport }) {
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const input = useRef(null);
  function choose(value) {
    if (value) {
      if (!value.name.toLowerCase().endsWith(".xlsx") || value.size > 5 * 1024 * 1024) {
        setError("Selecione um arquivo .xlsx de até 5 MB.");
        setFile(null);
      } else {
        setFile(value);
        setError("");
      }
    }
  }
  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await onImport(file);
    } catch (erro) {
      setError(erro.message);
      setBusy(false);
    }
  }
  return <Dialog onClose={busy ? () => {} : onClose} label="Nova cotação">
    <div className="dialog-head"><div className="tile pale"><FileSpreadsheet size={21}/></div><button className="icon-btn" aria-label="Fechar" disabled={busy} onClick={onClose}><X size={20}/></button></div>
    <h2>Nova cotação</h2>
    <p>Na primeira linha da aba ativa, use <b>Descrição</b> e <b>Quantidade</b>, <b>Qtd</b> ou <b>Qtde</b>. A coluna <b>Código</b> é opcional.</p>
    <form onSubmit={submit}>
      <input ref={input} type="file" accept=".xlsx" hidden onChange={e => choose(e.target.files[0])}/>
      <button type="button" className="drop" onClick={() => input.current?.click()}
        onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); choose(e.dataTransfer.files[0]); }}>
        <UploadCloud size={27}/><b>{file?.name || "Clique ou arraste sua planilha"}</b><span>Excel .xlsx · até 5 MB</span>
      </button>
      {error && <p role="alert" className="error-text">{error}</p>}
      <div className="dialog-actions"><Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancelar</Button>
        <Button type="submit" disabled={!file || busy}>{busy ? "Importando…" : "Iniciar cotação"} <ArrowRight size={15}/></Button></div>
    </form>
  </Dialog>;
}

function OfferDrawer({ jobId, row, decision, state, onClose, onDecision }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [analysis, setAnalysis] = useState(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [analysisError, setAnalysisError] = useState("");
  async function analyze() {
    setAnalyzing(true);
    setAnalysisError("");
    try {
      setAnalysis(await api(`/api/cotacoes/${jobId}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ line: row.line }),
      }));
    } catch (erro) { setAnalysisError(erro.message); }
    finally { setAnalyzing(false); }
  }
  async function act(action, offer, checks) {
    setBusy(true);
    setError("");
    try { await onDecision(row.line, action, offer, checks); }
    catch (erro) { setError(erro.message); }
    finally { setBusy(false); }
  }
  const offers = row.offers.map((offer, index) => ({ offer, index })).sort((a, b) => {
    const priority = o => o.reason === "Elegível" ? 0 : requisitosOferta(row, o) ? 1 : 2;
    return priority(a.offer) - priority(b.offer) || a.index - b.index;
  });
  return <Dialog side onClose={onClose} label="Detalhes do item">
    <div className="dialog-head"><div className="tile pale"><Package size={20}/></div><button className="icon-btn" aria-label="Fechar" onClick={onClose}><X size={20}/></button></div>
    <h2>{row.description}</h2>
    <div className="drawer-sub"><span>{row.code || `Linha ${row.line}`} · {row.quantity ?? "—"} un.</span><Pill value={badge(row, {[row.line]: decision})}/></div>
    <div className="drawer-section"><h3>Ofertas encontradas</h3><span>{offers.length}</span></div>
    {!offers.length && <div className="empty mini"><Inbox size={24}/><b>Nenhuma oferta disponível para revisar.</b></div>}
    {state === "done" && !decision && !analysis && offers.some(({ offer }) => {
      const checks = requisitosOferta(row, offer);
      return checks?.stock || checks?.compatibility;
    }) && <div className="analysis-action">
      <Button variant="outline" disabled={analyzing} onClick={analyze}>{analyzing ? "Comparando ofertas…" : "Comparar ofertas com IA"}</Button>
      {analysisError && <p role="alert" className="error-text">{analysisError}</p>}
    </div>}
    <div className="offers">
      {offers.map(({ offer, index }) => {
        const requirements = requisitosOferta(row, offer);
        const note = analysis?.observacoes.find(item => item.oferta === index);
        const approved = decision?.offer === index;
        return <article className="offer" key={index}>
        <div className="offer-heading"><b>{offer.title}</b><strong>{format(offer.price)}</strong></div>
        <div className="offer-code">{offer.code || "Sem código"}{offer.branch && ` · ${offer.branch}`}</div>
        <div className="offer-meta"><span>Mínimo <b>{offer.minimum}</b></span><span>Saldo <b>{offer.balance ?? "A confirmar"}</b></span></div>
        <p>{offer.reason === "Descrição diferente" ? "Aplicação da peça a confirmar" : offer.reason}{offer.stock && !["InStock", "OutOfStock"].includes(offer.stock) ? ` · ${offer.stock}` : ""}</p>
        {note && <aside className="analysis-note"><b>Conferência sugerida pela IA</b>
          <blockquote>“{note.evidencia}”</blockquote><p>{note.pendencia}</p></aside>}
        <form className="offer-review" onSubmit={e => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          act("approve", index, { confirmedCompatibility: form.has("application"), confirmedStock: form.has("stock") });
        }}>
          {state === "done" && requirements && !approved && <div className="offer-checks">
            {requirements.compatibility && <label><input type="checkbox" name="application" required/> Conferi que a peça serve na aplicação pedida</label>}
            {requirements.stock && <label><input type="checkbox" name="stock" required/> Confirmei a disponibilidade da quantidade pedida</label>}
          </div>}
          <div className="offer-actions">
          {offer.url?.startsWith("https://loja.realduasrodas.com.br/") && <a href={offer.url} target="_blank" rel="noreferrer">Ver na loja <ArrowUpRight size={14}/></a>}
          {requirements && state === "done" && <Button type="submit" size="sm" disabled={busy || approved}>
            <Check size={14}/>{approved ? "Aprovado" : "Aprovar oferta"}
          </Button>}
          </div>
        </form>
      </article>;
      })}
    </div>
    {error && <p role="alert" className="error-text">{error}</p>}
    {state === "done" && <div className="drawer-footer">
      {decision ? <Button variant="outline" disabled={busy} onClick={() => act("clear")}>Desfazer decisão</Button>
        : <Button variant="outline" disabled={busy} onClick={() => act("dismiss")}>Dispensar item</Button>}
    </div>}
  </Dialog>;
}

export default function Dashboard() {
  const [job, setJob] = useState(example);
  const [history, setHistory] = useState([]);
  const [view, setView] = useState("quotes");
  const [filter, setFilter] = useState("all");
  const [query, setQuery] = useState("");
  const [descending, setDescending] = useState(false);
  const [dialog, setDialog] = useState(null);
  const [selectedLine, setSelectedLine] = useState(null);
  const [error, setError] = useState("");
  const searchRef = useRef(null);
  const currentId = useRef(example.id);
  const reviewCount = job.rows.filter(row => badge(row, job.decisions).group === "review").length;
  const readyCount = job.rows.filter(row => badge(row, job.decisions).group === "ready").length;
  const selected = job.rows.find(row => row.line === selectedLine);
  const active = isRunning(job);

  useEffect(() => {
    api("/api/cotacoes").then(lista => {
      setHistory(lista);
      const recente = lista.find(item => item.status !== "error");
      if (recente) return api(`/api/cotacoes/${recente.id}`);
      return api("/api/cotacoes/exemplo");
    }).then(data => {
      if (currentId.current === example.id) {
        currentId.current = data.id;
        setJob(data);
      }
    }).catch(erro => setError(erro.message));
  }, []);

  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    const tick = setInterval(async () => {
      try {
        const data = await api(`/api/cotacoes/${job.id}`);
        if (cancelled || currentId.current !== job.id) return;
        setJob(data);
        if (!isRunning(data)) setHistory(await api("/api/cotacoes"));
      } catch (erro) {
        if (!cancelled) setError(erro.message);
      }
    }, 1300);
    return () => { cancelled = true; clearInterval(tick); };
  }, [active, job.id]);

  useEffect(() => {
    function focusSearch(event) {
      if (event.key === "/" && !dialog && !["INPUT", "TEXTAREA"].includes(event.target.tagName) && selectedLine == null) {
        event.preventDefault();
        searchRef.current?.focus();
      }
    }
    window.addEventListener("keydown", focusSearch);
    return () => window.removeEventListener("keydown", focusSearch);
  }, [dialog, selectedLine]);

  async function openJob(id) {
    setError("");
    currentId.current = id;
    try {
      const data = await api(`/api/cotacoes/${id}`);
      if (currentId.current !== id) return;
      setJob(data);
      setView("quotes");
      setFilter("all");
      setQuery("");
      setDialog(null);
      setSelectedLine(null);
    } catch (erro) { setError(erro.message); }
  }

  async function importFile(file) {
    const form = new FormData();
    form.set("planilha", file);
    const { id } = await api("/api/cotacoes", { method: "POST", body: form });
    await openJob(id);
    setHistory(await api("/api/cotacoes"));
  }

  async function updateDecision(line, action, offer, checks) {
    setJob(await api(`/api/cotacoes/${job.id}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ line, action, offer, ...checks }),
    }));
  }

  function navigate(next) {
    setView(next);
    setFilter("all");
    setQuery("");
    window.scrollTo({ top: 0 });
  }

  const search = query.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase().trim();
  const visible = job.rows.filter(row => {
    const group = badge(row, job.decisions).group;
    const text = `${row.description} ${row.code}`.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();
    return (view !== "review" || group === "review") && (filter === "all" || group === filter) && text.includes(search);
  }).sort((a, b) => descending ? b.line - a.line : a.line - b.line);

  const tabs = [
    { id: "quotes", label: "Cotações", icon: ClipboardList },
    { id: "review", label: "Fila de revisão", icon: Inbox },
    { id: "history", label: "Histórico", icon: Clock3 },
    { id: "connection", label: "Conexão", icon: Settings2 },
  ];
  const title = tabs.find(tab => tab.id === view).label;
  const hasTable = view === "quotes" || view === "review";
  const summaries = [
    { label: "Itens na cotação", value: job.total ?? 0, icon: ClipboardList },
    { label: "Itens elegíveis", value: readyCount, icon: Check },
    { label: "Em revisão", value: reviewCount, icon: Inbox },
  ];
  const descriptions = {
    quotes: "Compare preços e acompanhe os itens da sua lista de compras.",
    review: "Confira estoque e aplicação antes de aprovar cada oferta.",
    history: "Selecione uma planilha para consultar seus resultados.",
    connection: "Consulte o fornecedor e as instruções de acesso ao catálogo.",
  };

  return <div className="app-shell">
    <header className="rail">
      <button className="brand" aria-label="Vértice Compras, início" onClick={() => navigate("quotes")}>
        <span className="brand-icon"><Layers3 size={24}/></span><span className="brand-wordmark">Vértice<span>COMPRAS</span></span>
      </button>
      <nav aria-label="Área de trabalho">
        {tabs.map(({ id, label, icon: Icon }) => <button key={id} className={view === id ? "nav active" : "nav"} onClick={() => navigate(id)} aria-current={view === id ? "page" : undefined}>
          <Icon size={17}/><span>{label}</span>
        </button>)}
      </nav>
      <button className="supplier" onClick={() => navigate("connection")}><Link2 size={16}/><span>Real Duas Rodas</span><ArrowUpRight size={14}/></button>
    </header>
    <main>
      <div className="toolbar"><span>Área de compras</span><ChevronRight size={14}/><b>{title}</b>
        <Button disabled={active} onClick={() => setDialog("import")}><Plus size={16}/> Nova cotação</Button>
      </div>
      <section className="workspace-heading">
        <div>
          <h1>{view === "quotes" ? "Painel de cotações" : title}</h1>
          <p>{descriptions[view]}</p>
          {view === "quotes" && <Button asChild variant="outline" size="sm" className="mt-3">
            <a href="/agente">Abrir agente de cotação <ArrowUpRight size={15}/></a>
          </Button>}
        </div>
        <div className="catalog-grid" aria-hidden="true"><GridMotion items={catalogTiles} rows={2} angle={-13} radius={6} gap={8} speed={5} parallax={0.14} fade={0} dim={0} tileColor="#434343" textColor="#eeeeee"/></div>
      </section>
        {error && <div className="notice error" role="alert"><CircleAlert size={19}/><span>{error}</span><button className="icon-btn" aria-label="Dispensar aviso" onClick={() => setError("")}><X size={16}/></button></div>}

        {active && hasTable && <div className="notice live" role="status"><Clock3 size={22}/><div>
          <b>{job.status === "login" ? "Aguardando login no Edge" : "Consultando catálogo"}</b>
          <p>{job.status === "login" ? "Faça login na janela da loja. A pesquisa começa assim que o catálogo abrir." : `${job.rows.length} de ${job.total || "…"} itens processados`}</p>
        </div></div>}
        {job.status === "error" && hasTable && <div className="notice error" role="alert"><CircleAlert size={19}/>{job.error}</div>}

        {hasTable && <>
          {view === "quotes" && <div className="summary-grid" aria-label="Resumo da cotação">
            {summaries.map(({ label, value, icon: Icon }, index) => {
              const content = <><span className="metric-label"><Icon size={17}/>{label}</span><strong><CountUp to={value} decimals={0} duration={0.45}/></strong></>;
              return index === 2
                ? <button className="metric review-metric" key={label} onClick={() => navigate("review")}>{content}<ArrowUpRight className="metric-arrow" size={19}/></button>
                : <div className="metric" key={label}>{content}</div>;
            })}
          </div>}
          <div className="work-heading" id="resultados">
            <div className="work-title"><span className="eyebrow">{view === "review" ? "Revisão da cotação" : "Cotação em exibição"}</span><h2>{job.name}</h2></div>
          </div>
          <Card as="section" className="quote-card gap-0 py-0" aria-label="Itens da cotação">
            <div className="quote-head">
              <div className="quote-name"><div className="tile pale"><FileSpreadsheet size={19}/></div><div>
                <div className="quote-title"><h3>Itens da cotação</h3>{job.id === example.id && <Badge>Exemplo</Badge>}</div>
                <p>{job.createdAt ? new Date(job.createdAt).toLocaleDateString("pt-BR", {timeZone: "America/Bahia"}) + " · " : ""}Real Duas Rodas</p>
              </div></div>
              {job.rows.length > 0 && <Button asChild variant="outline" size="sm"><a href={`/api/cotacoes/${job.id}?exportar`}><ArrowDownToLine size={16}/> Exportar Excel</a></Button>}
            </div>
            <div className="table-tools">
              <div className="filter-tabs" role="group" aria-label="Filtrar por situação">
                {view === "quotes" ? [["all", "Todos", job.rows.length], ["review", "Em revisão", reviewCount], ["ready", "Elegíveis", readyCount]].map(([id, label, count]) =>
                  <button className={filter === id ? "selected" : ""} key={id} aria-pressed={filter === id} onClick={() => setFilter(id)}>{label} <span>{count}</span></button>)
                  : <span className="review-label"><ListFilter size={16}/>{reviewCount} itens em revisão</span>}
              </div>
              <label className="search"><Search size={16}/><Input ref={searchRef} value={query} onChange={e => setQuery(e.target.value)} placeholder="Buscar item…" aria-label="Buscar item" className="h-auto border-0 px-0 py-0 shadow-none focus-visible:ring-0"/>{query ? <button aria-label="Limpar busca" onClick={() => setQuery("")}><X size={14}/></button> : <kbd>/</kbd>}</label>
            </div>
            <div className="table-scroll"><table>
              <thead><tr><th><button onClick={() => setDescending(!descending)}>Produto <ArrowDownUp size={13}/></button></th><th>Qtd.</th><th>Preço unitário</th><th>Subtotal</th><th>Situação</th><th aria-label="Detalhes"/></tr></thead>
              <tbody>{visible.map(row => {
                const choice = job.decisions[row.line]?.offer;
                const dismissed = job.decisions[row.line]?.label === "Dispensado";
                const price = dismissed ? null : choice != null ? row.offers[choice].price : row.unitPrice;
                const subtotal = dismissed ? null : choice != null ? Number(price) * row.quantity : row.subtotal;
                const range = price == null && !dismissed ? faixaCandidatos(row) : null;
                return <tr key={row.line}>
                  <td><button className="product" onClick={() => setSelectedLine(row.line)}><div className="product-icon"><Package size={16}/></div><div><strong>{row.description}</strong><span>{row.code || row.offers.find(o => o.reason !== "Descrição diferente" && o.code)?.code || `Linha ${row.line}`}</span></div></button></td>
                  <td className="numeric">{row.quantity ?? "—"}</td><td className="numeric">{range
                    ? <><span className="candidate-price">{formatRange(range)}</span><span className="candidate-label">Candidatos · a confirmar</span></>
                    : format(price)}</td><td className="numeric emph">{format(subtotal)}</td>
                  <td><Pill value={badge(row, job.decisions)}/></td>
                  <td><button className="icon-btn row-action" aria-label={`Ver ofertas de ${row.description}`} onClick={() => setSelectedLine(row.line)}><ChevronRight size={17}/></button></td>
                </tr>;
              })}</tbody>
            </table></div>
            {!visible.length && <div className="empty"><Inbox size={26}/><b>{active ? "Aguardando os primeiros resultados" : "Nenhum item encontrado"}</b><span>{active ? "Os itens aparecem conforme a consulta avança." : "Experimente outro termo ou filtro."}</span></div>}
            <div className="table-footer">{visible.length} de {job.rows.length} itens exibidos</div>
          </Card>
        </>}

        {view === "history" && <Card as="section" className="quote-card gap-0 py-0">
          {[...history, example].map(item => <button className="history-row" key={item.id} onClick={() => openJob(item.id)}>
            <div className="tile pale"><FileSpreadsheet size={19}/></div><div><b>{item.name}</b><span>{item.id === example.id ? "Cotação de exemplo" : `${item.total} itens · ${new Date(item.createdAt).toLocaleDateString("pt-BR", {timeZone: "America/Bahia"})}`}</span></div><ChevronRight size={18}/>
          </button>)}
        </Card>}

        {view === "connection" && <Card as="section" className="quote-card connection flex-row">
          <div className="tile pale"><Link2 size={22}/></div><div>
            <h2>Real Duas Rodas</h2><p>As consultas usam uma sessão local no Microsoft Edge. Quando a loja solicitar login, entre diretamente na janela aberta pelo agente.</p>
            <div className="connection-actions"><Button asChild variant="outline"><a target="_blank" rel="noreferrer" href="https://loja.realduasrodas.com.br/home">Abrir loja <ArrowUpRight size={15}/></a></Button>
              <Button variant="outline" onClick={() => navigate("quotes")}><ArrowLeft size={15}/> Voltar às cotações</Button></div>
          </div>
        </Card>}
      </main>
    {dialog === "import" && <ImportDialog onClose={() => setDialog(null)} onImport={importFile}/>}
    {selected && <OfferDrawer jobId={job.id} key={`${job.id}-${selected.line}`} row={selected} decision={job.decisions[selected.line]} state={job.status}
      onClose={() => setSelectedLine(null)} onDecision={updateDecision}/>}
  </div>;
}

