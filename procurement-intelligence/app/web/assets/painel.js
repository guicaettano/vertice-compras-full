import { findErpProducts, signInErp } from "./erp.js";

const byId = (id) => document.getElementById(id);
const content = byId("content");
const dialog = byId("dialog");
const dialogBody = byId("dialog-body");
const collator = new Intl.Collator("pt-BR", { sensitivity: "base" });
const number = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 2 });
const percent = new Intl.NumberFormat("pt-BR", { style: "percent", maximumFractionDigits: 1 });
const date = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short", timeZone: "America/Bahia" });
const pageSize = 12;
const state = {
  batches: [], batch: null, result: null, pairs: [], view: "overview",
  busy: false, review: { query: "", filter: "priority", page: 0 }, offers: { query: "", filter: "all", page: 0 },
  application: { query: "", page: 0 },
  graph: { query: "", offerId: null },
  erp: { config: undefined, token: null, request: null },
  purchases: new Map(),
  manualPairs: new Map(),
  manualQuery: "",
  manualOnlyMarked: false,
};

const reviewFilters = [
  ["priority", "Para conferir"], ["exact", "Mesma marca e referência"],
  ["conflict", "Com divergências"], ["all", "Todos"],
];

const attributes = {
  unidade_padronizada: "Unidade de venda", embalagem: "Embalagem", quantidade_por_embalagem: "Conteúdo da embalagem",
  referencia: "Referência", marca: "Marca", dimensoes: "Medidas", lado: "Lado", material: "Material",
  modelo: "Modelo", categoria: "Categoria", codigo_interno: "Código interno", ean_gtin: "EAN / GTIN",
  rolamento: "Rolamento", tensao: "Tensão", cor: "Cor", diametro: "Diâmetro",
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function icon(name) {
  return `<svg aria-hidden="true"><use href="/painel-assets/icons.svg#${name}"></use></svg>`;
}

function normalize(value) {
  return String(value ?? "").toLocaleLowerCase("pt-BR").normalize("NFD").replace(/\p{Diacritic}/gu, "").trim();
}

function display(text, fallback = "Não informado") {
  return escapeHtml(text ?? fallback);
}

function labelCase(text) {
  if (!text) return "";
  return text[0].toLocaleUpperCase("pt-BR") + text.slice(1);
}

function vendorName(vendor) {
  if (normalize(vendor) === "companhia brasileira de distribuicao") return "Pellegrino";
  if (normalize(vendor) === "real duas rodas") return "Real Duas Rodas";
  return vendor || "Fornecedor não identificado";
}

function money(value, currency) {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  if (!/^[A-Z]{3}$/i.test(currency || "")) return number.format(Number(value));
  return new Intl.NumberFormat("pt-BR", { style: "currency", currency, maximumFractionDigits: 4 }).format(Number(value));
}

function route(suffix = "") {
  return `/cotacoes/${encodeURIComponent(state.batch.id)}${suffix}`;
}

async function api(path, options = {}, decode = (response) => response.json()) {
  const response = await fetch(path, options);
  if (response.ok) return decode(response);
  const body = await response.json().catch(() => ({}));
  const detail = Array.isArray(body.detail) ? body.detail.map((issue) => issue.msg).join(". ") : body.detail;
  throw new Error(detail || `A solicitação falhou (HTTP ${response.status}).`);
}

function post(path, data, decode) {
  return api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }, decode);
}

function notice(text = "", error = false) {
  const box = byId("message");
  box.hidden = !text;
  box.textContent = text;
  box.classList.toggle("error", error);
  box.setAttribute("role", error ? "alert" : "status");
}

function showDialog(title, body) {
  byId("dialog-title").textContent = title;
  dialogBody.innerHTML = body;
  if (!dialog.open) dialog.showModal();
}

function dialogError(error) {
  const block = dialogBody.querySelector('.field-error[role="alert"]');
  block.textContent = error.message;
  block.hidden = false;
}

function busy(value) {
  state.busy = value;
  for (const id of ["new-batch", "process", "batch-picker", "close-dialog"]) byId(id).disabled = value;
  dialogBody.querySelectorAll("button, input, textarea").forEach((field) => { field.disabled = value; });
}

function statusOf(status) {
  const statuses = {
    PROCESSADA: ["Processada", ""], RECEBIDA: ["Aguardando processamento", "neutral"],
    EXTRAIDA: ["Extraído", ""], REVISAO_EXTRACAO: ["Revisar extração", "warning"], FALHA_EXTRACAO: ["PDF com erro", "warning"],
  };
  return statuses[status] || [status || "Sem status", "neutral"];
}

function renderBar() {
  const batch = state.batch;
  byId("batch-bar").hidden = !batch;
  byId("export").hidden = !batch || !state.result || batch.status === "RECEBIDA";
  if (!batch) return;
  byId("export").href = `/relatorios/${encodeURIComponent(batch.id)}/excel`;
  const picker = byId("batch-picker");
  picker.replaceChildren(...state.batches.map((summary) => {
    const names = summary.arquivos?.join(" + ") || "Lote de cotações";
    const option = new Option(`${names} · ${date.format(new Date(summary.criado_em))}`, summary.id);
    option.title = names;
    return option;
  }));
  picker.value = batch.id;
  const status = byId("batch-status");
  const [text, tone] = statusOf(batch.status);
  status.textContent = text;
  status.className = `badge ${tone}`;
  const processButton = byId("process");
  processButton.hidden = false;
  processButton.textContent = batch.status === "PROCESSADA" ? "Reprocessar" : "Processar lote";
}

function rememberBatch(batch) {
  const summary = { ...batch, arquivos: batch.cotacoes.map((quote) => quote.arquivo_pdf) };
  delete summary.cotacoes;
  const existing = state.batches.findIndex((entry) => entry.id === batch.id);
  if (existing < 0) state.batches.unshift(summary);
  else state.batches[existing] = summary;
  state.batch = batch;
}

async function openBatch(key, batch = null) {
  content.setAttribute("aria-busy", "true");
  content.innerHTML = '<div class="loading" role="status">Carregando lote…</div>';
  try {
    const next = batch ?? await api(`/cotacoes/${encodeURIComponent(key)}`);
    const prefix = `/cotacoes/${encodeURIComponent(next.id)}`;
    const [result, pairs] = await Promise.all([
      api(prefix + "/resultado"), api(prefix + "/correspondencias"),
    ]);
    rememberBatch(next);
    state.result = result;
    state.offerById = new Map(result.ofertas.map((offer) => [offer.item_id, offer]));
    if (!state.offerById.has(state.graph.offerId)) state.graph = { query: "", offerId: null };
    const purchase = state.purchases.get(next.id);
    if (purchase) {
      purchase.result = null;
      for (const id of purchase.lines.keys()) if (!state.offerById.has(id)) purchase.lines.delete(id);
    }
    state.manualCandidates = pairs.filter((pair) => pair.status !== "SEM_CORRESPONDENCIA" &&
      state.offerById.has(pair.item_a_id) && state.offerById.has(pair.item_b_id));
    state.pairs = pairs.filter((pair) => pair.status === "REVISAO_HUMANA");
    state.pairChecks = new Map(state.pairs.map((pair) => [pair.id, checkPair(pair)]));
    state.pairs.sort((a, b) => state.pairChecks.get(a.id).rank - state.pairChecks.get(b.id).rank ||
      b.dados.score - a.dados.score || a.id.localeCompare(b.id));
    const url = new URL(location.href);
    url.searchParams.set("lote", next.id);
    history.replaceState(null, "", url);
  } finally {
    content.setAttribute("aria-busy", "false");
    render();
  }
}

function metric(label, value, glyph, highlight = "") {
  return `<div class="metric ${highlight}"><div class="metric-label">${label}${icon(glyph)}</div><strong>${number.format(value)}</strong></div>`;
}

function empty(title, text) {
  return `<div class="empty"><strong>${title}</strong>${text}</div>`;
}

function statusBadge(status) {
  const [label, tone] = statusOf(status);
  return `<span class="badge ${tone}">${escapeHtml(label)}</span>`;
}

function recommendationTable(recommendations) {
  if (!recommendations.length) return empty("Nenhum preço recomendado", "Confira os pares da fila e os dados de cada oferta.");
  const rows = recommendations.map((row) => {
    const winner = row.alternativas.find((offer) => offer.item_id === row.item_vencedor_id);
    return `<tr>
      <td class="recommendation-cell"><strong>${display(labelCase(row.descricao_padronizada))}</strong>
        <span class="cell-note">${display(winner?.codigo, row.unidade)}</span></td>
      <td>${display(vendorName(row.melhor_fornecedor))}</td>
      <td class="num"><strong class="offer-price">${display(money(row.melhor_custo_comparado, row.moeda))}</strong>
        <span class="cell-note">por ${display(row.unidade)}</span></td>
      <td class="num">${display(money(row.economia_absoluta, row.moeda))}
        <span class="cell-note">${row.economia_percentual == null ? "" : percent.format(row.economia_percentual)}</span></td></tr>`;
  }).join("");
  return `<div class="table-scroll"><table class="recommendation-table">
    <thead><tr><th scope="col">Produto</th><th scope="col">Fornecedor</th><th scope="col" class="num">Preço comparado</th><th scope="col" class="num">Economia</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <p class="context-note">${recommendations.some((row) => row.base_comparacao === "preco_unitario")
      ? "A comparação usa o preço cotado quando faltam ajustes por item." : "Comparação pelo custo unitário completo."}</p>`;
}

function missingUnit(quote, offer) {
  const row = `${offer.pagina}:${offer.linha}`;
  return offer.unidade_original == null && !quote.mapeamento?.correcoes?.[row]?.unidade;
}

function quoteOffers(quote) {
  return state.result.ofertas.filter((offer) => offer.cotacao_id === quote.id);
}

function documentList() {
  return state.batch.cotacoes.map((quote) => {
    const offers = quoteOffers(quote);
    const canConfirm = offers.some((offer) => missingUnit(quote, offer)) && !offers.some((offer) => offer.item_canonico);
    const terms = [quote.termos.frete && `Frete ${quote.termos.frete}`, quote.termos.condicoes_pagamento].filter(Boolean);
    return `<div class="document">
      <span class="doc-icon">${icon("file")}</span>
      <div><strong>${display(vendorName(quote.termos.fornecedor))}</strong><span class="filename">${display(quote.arquivo_pdf)} · ${offers.length} ${offers.length === 1 ? "oferta" : "ofertas"}</span>
        ${terms.length ? `<span class="filename">${display(terms.join(" · "))}</span>` : ""}</div>
      ${canConfirm ? `<button class="text-button" type="button" data-units="${display(quote.id)}">Confirmar unidades</button>` : ""}
      ${statusBadge(quote.status)}</div>
      ${quote.avisos.length ? `<p class="document-warnings">${display(quote.avisos.join(" · "))}</p>` : ""}`;
  }).join("");
}

function sameReference(pair) {
  return Boolean(pair.dados.evidencias.identificadores?.includes("referencia"));
}

function checkPair(pair) {
  const { divergencias } = pair.dados.evidencias;
  const offerA = state.offerById.get(pair.item_a_id);
  const offerB = state.offerById.get(pair.item_b_id);
  const presentation = presentationToConfirm(pair, offerA, offerB);
  const hard = Object.keys(divergencias).filter((key) => divergencias[key].tipo === "conflito" &&
    (!presentation || !saleFields.has(key)));
  const exact = sameReference(pair);
  const sprocket = pair.dados.evidencias.coroa_compativel;
  const fields = hard.length ? hard : Object.keys(divergencias);
  return {
    presentation, blocked: hard.length > 0, exact, offerA, offerB,
    rank: hard.length ? 2 : exact ? 0 : 1,
    label: hard.length ? "Divergência nos dados" : exact ? "Mesma marca e referência" :
      sprocket ? "Conferir referência da coroa" : "Conferir equivalência",
    summary: fields.length ? fields.map((key) => attributes[key] || key.replaceAll("_", " ")).join(", ") :
      sprocket ? "Mesma marca, moto e número de dentes" : "Identidade da peça",
  };
}

function inReviewFilter(pair, filter) {
  const { rank, exact } = state.pairChecks.get(pair.id);
  if (filter === "priority") return rank < 2;
  if (filter === "exact") return exact;
  if (filter === "conflict") return rank === 2;
  return true;
}

function reviewFilterBar() {
  return `<div class="review-filters" role="group" aria-label="Prioridade da revisão">${reviewFilters.map(([key, label]) => {
    const count = state.pairs.filter((pair) => inReviewFilter(pair, key)).length;
    return `<button type="button" data-review-filter="${key}" aria-pressed="${state.review.filter === key}">
      ${label} <span>${number.format(count)}</span></button>`;
  }).join("")}</div>`;
}

function descriptions(match) {
  const { a, b } = match.dados.evidencias;
  return [a.original.descricao, b.original.descricao];
}

function reviewRow(pair) {
  const [a, b] = descriptions(pair);
  const { label, summary } = state.pairChecks.get(pair.id);
  return `<button type="button" class="review-row" data-pair="${display(pair.id)}">
    <span class="review-row-top"><span>${display(a)}</span>${icon("chevron-right")}</span>
    <p>${display(b)}</p>
    <p>${label} · ${display(summary)}</p>
  </button>`;
}

function overview() {
  const recommendations = state.result.recomendacoes.filter((row) => row.status === "RECOMENDADO");
  const suppliers = new Set(state.result.ofertas.map((offer) => offer.fornecedor_id).filter(Boolean)).size;
  const preview = state.pairs.filter((pair) => inReviewFilter(pair, "priority")).slice(0, 3);
  const alternatives = state.result.alternativas_aplicacao || [];
  let previewContent = empty("Fila vazia", "Os pares que precisam de confirmação aparecem aqui após o processamento.");
  if (preview.length) previewContent = preview.map(reviewRow).join("");
  else if (state.pairs.length) previewContent = empty("Nenhum par prioritário", "Consulte os pares com divergências na fila.");
  return `<section class="metrics" aria-label="Resumo do lote">
    ${metric("Fornecedores", suppliers, "store")}
    ${metric("Ofertas", state.result.ofertas.length, "boxes")}
    ${metric("Recomendações", recommendations.length, "check", "highlight")}
    ${metric("Pares em revisão", state.pairs.length, "review")}
  </section>
  <div class="dashboard"><div class="dashboard-main">
    <section class="card"><header class="card-head"><div><h2>Melhores preços</h2></div></header>
      ${recommendationTable(recommendations)}</section>
    <section class="card"><header class="card-head"><div><h2>Arquivos do lote</h2></div></header>
      ${documentList()}</section>
  </div>
  <div class="dashboard-main"><section class="card"><header class="card-head"><div><h2>Fila de revisão</h2></div>
    ${state.pairs.length ? `<button class="text-button" type="button" data-view="review">Ver fila ${icon("arrow-right")}</button>` : ""}</header>
    ${previewContent}
  </section>
  <section class="card"><header class="card-head"><div><h2>Por aplicação</h2></div>
    ${alternatives.length ? `<button class="text-button" type="button" data-view="application">Ver alternativas ${icon("arrow-right")}</button>` : ""}</header>
    ${alternatives.length ? `<p class="empty"><strong>${number.format(alternatives.length)} alternativas para conferir</strong>Compare as aplicações e os preços de outras marcas.</p>`
      : empty("Nenhuma alternativa identificada", "As sugestões exigem tipo de peça, veículo e anos em comum nas cotações.")}
  </section></div></div>`;
}

function pagination(length, key) {
  const page = state[key].page;
  if (!length) return "";
  return `<div class="pagination"><span>${page * pageSize + 1}–${Math.min((page + 1) * pageSize, length)} de ${length}</span>
    ${length > pageSize ? `<div><button class="button secondary" type="button" data-page="-1" ${page === 0 ? "disabled" : ""}>Anterior</button>
    <button class="button secondary" type="button" data-page="1" ${(page + 1) * pageSize >= length ? "disabled" : ""}>Próxima</button></div>` : ""}</div>`;
}

function yearRange(pair) {
  return pair.ano_inicio === pair.ano_fim ? String(pair.ano_inicio) : `${pair.ano_inicio}–${pair.ano_fim}`;
}

function applicationOffer(offer, versions) {
  const identifiers = [offer.marca && labelCase(offer.marca), offer.referencia?.toUpperCase() || offer.codigo].filter(Boolean);
  return `<strong>${display(vendorName(offer.fornecedor))}</strong>
    <span class="cell-note">${display(identifiers.join(" · "))}</span>
    <span class="offer-price">${display(money(offer.preco_por_unidade_venda, offer.moeda))}</span>
    <span class="cell-note">${display(offer.aplicacao)}</span>
    <span class="cell-note">Versão: ${versions.length ? display(versions.join(", ").toUpperCase()) : "a confirmar"}</span>
    <span class="cell-note">Qtd. cotada: ${display(offer.quantidade_cotada, "—")}</span>`;
}

function renderApplications() {
  const params = state.application;
  const query = normalize(params.query);
  const filtered = (state.result.alternativas_aplicacao || []).filter((pair) => {
    const offers = [pair.oferta_a_id, pair.oferta_b_id].map((id) => state.offerById.get(id));
    return normalize([pair.tipo_peca, pair.veiculo, yearRange(pair),
      ...offers.flatMap((offer) => [offer.codigo, offer.referencia, offer.marca, offer.aplicacao, offer.descricao_original]),
    ].join(" ")).includes(query);
  });
  params.page = Math.min(params.page, Math.max(0, Math.ceil(filtered.length / pageSize) - 1));
  const list = byId("list-results");
  if (!filtered.length) {
    list.innerHTML = empty("Nenhuma alternativa encontrada", "Busque por peça, veículo ou referência.");
    return;
  }
  const rows = filtered.slice(params.page * pageSize, (params.page + 1) * pageSize).map((pair) =>
    `<tr><td><strong>${display(pair.tipo_peca)}</strong><span class="cell-note">${display(pair.veiculo)}</span>
      <span class="badge">Anos em comum: ${yearRange(pair)}</span>
      ${pair.observacoes.map((note) => `<span class="cell-note">${display(note)}</span>`).join("")}</td>
      <td>${applicationOffer(state.offerById.get(pair.oferta_a_id), pair.versoes_a)}</td>
      <td>${applicationOffer(state.offerById.get(pair.oferta_b_id), pair.versoes_b)}</td></tr>`).join("");
  list.innerHTML = `<div class="table-scroll"><table class="application-table">
    <thead><tr><th scope="col">Aplicação em comum</th><th scope="col">Oferta 1</th><th scope="col">Oferta 2</th></tr></thead>
    <tbody>${rows}</tbody></table></div>${pagination(filtered.length, "application")}`;
}

function graphOffer(offer) {
  const code = offer.referencia?.toUpperCase() || offer.codigo;
  return `<strong>${display(offer.descricao_original)}</strong>
    <small>${display([offer.marca && labelCase(offer.marca), code].filter(Boolean).join(" · "), "Sem código")}</small>
    <small>${display(vendorName(offer.fornecedor), "Fornecedor não identificado")} · ${display(money(offer.preco_por_unidade_venda, offer.moeda))}</small>`;
}

function graphNode(offer, note = "") {
  return `<li><button type="button" class="graph-node" data-graph-offer="${display(offer.item_id)}">
    ${graphOffer(offer)}${note}</button></li>`;
}

function graphBranch(label, nodes) {
  return `<li class="graph-branch"><h3>${label}</h3><ul>${nodes.join("")}</ul></li>`;
}

function renderGraphSearch() {
  const query = normalize(state.graph.query);
  const offers = state.result.ofertas.filter((offer) =>
    normalize([purchaseProductLabel(offer), offer.marca, offer.aplicacao].join(" ")).includes(query));
  byId("graph-results").innerHTML = offers.length
    ? offers.map((offer) => `<li><button type="button" class="graph-node" data-graph-offer="${display(offer.item_id)}"
        aria-pressed="${state.graph.offerId === offer.item_id}">${graphOffer(offer)}</button></li>`).join("")
    : '<li class="empty">Nenhuma oferta encontrada.</li>';
  byId("graph-result-count").textContent = `${offers.length} ${offers.length === 1 ? "oferta encontrada" : "ofertas encontradas"}`;
}

function renderGraphDetail() {
  state.erp.request?.abort();
  const offer = state.offerById.get(state.graph.offerId);
  const detail = byId("graph-detail");
  if (!offer) {
    detail.innerHTML = empty("Escolha uma oferta", "Use a busca para encontrar a peça que você quer explorar.");
    return;
  }
  const id = offer.item_id;
  const canonical = offer.item_canonico && state.result.recomendacoes.find(
    (row) => row.item_canonico === offer.item_canonico);
  const sameItem = (canonical?.alternativas || []).filter((row) => row.item_id !== id);
  const applications = (state.result.alternativas_aplicacao || []).filter(
    (row) => row.oferta_a_id === id || row.oferta_b_id === id);
  const inReview = state.pairs.filter((row) =>
    (row.item_a_id === id || row.item_b_id === id) &&
    state.offerById.has(row.item_a_id) && state.offerById.has(row.item_b_id));
  const branches = [];
  if (canonical) {
    const item = `<li><div class="graph-node graph-fact"><strong>${display(canonical.descricao_padronizada)}</strong>
      <small>Item do catálogo</small></div></li>`;
    branches.push(graphBranch("Identidade no catálogo", [item, ...sameItem.map((row) => graphNode(row))]));
  }
  if (offer.fornecedor) {
    const supplier = display(vendorName(offer.fornecedor));
    branches.push(graphBranch("Fornecedor da oferta", [
      `<li><button type="button" class="graph-node" data-graph-supplier="${supplier}">
        <strong>${supplier}</strong><small>Ver outras ofertas do fornecedor</small></button></li>`,
    ]));
  }
  if (offer.aplicacao) {
    branches.push(graphBranch("Aplicação informada na cotação", [
      `<li><div class="graph-node graph-fact">${display(offer.aplicacao)}</div></li>`,
    ]));
  }
  if (applications.length) {
    branches.push(graphBranch("Alternativas por aplicação · a confirmar", applications.map((row) => {
      const other = state.offerById.get(row.oferta_a_id === id ? row.oferta_b_id : row.oferta_a_id);
      return graphNode(other, `<small>${display(row.veiculo)} · ${yearRange(row)}</small>
        ${row.observacoes.map((note) => `<small>${display(note)}</small>`).join("")}`);
    })));
  }
  detail.innerHTML = `<div class="graph-node graph-root" tabindex="-1" id="graph-root">
    <small>Oferta selecionada</small>${graphOffer(offer)}</div>
    ${branches.length ? `<ul class="graph-branches">${branches.join("")}</ul>` : ""}
    ${inReview.length ? `<details class="graph-review"><summary>${inReview.length} ${inReview.length === 1 ? "par em revisão" : "pares em revisão"}</summary>
      <ul>${inReview.map((row) => {
        const other = state.offerById.get(row.item_a_id === id ? row.item_b_id : row.item_a_id);
        return graphNode(other, `<small>${display(row.dados.justificativa)}</small>`);
      }).join("")}</ul></details>` : ""}
    ${!branches.length && !inReview.length ? '<p class="graph-review">Sem relações registradas para esta oferta.</p>' : ""}
    <div id="graph-erp"></div>`;
  showGraphErp();
}

async function showGraphErp() {
  const panel = byId("graph-erp");
  if (!panel) return;
  try {
    state.erp.config ??= await api("/integracoes/erp");
  } catch {
    if (panel.isConnected) panel.textContent = "Configuração do ERP indisponível.";
    return;
  }
  if (!panel.isConnected || !state.erp.config) return;
  panel.className = "graph-erp";
  panel.innerHTML = `<h3>Catálogo ERP</h3>
    ${state.erp.token ? '<button class="button secondary" type="button" id="graph-erp-lookup">Consultar CCI e TagPlus</button> <button class="text-button" type="button" id="graph-erp-disconnect">Desconectar</button>' :
    `<form id="graph-erp-login">
       <label class="field">E-mail do Estoque Operator<input type="email" name="email" autocomplete="username" required></label>
       <label class="field">Senha<input type="password" name="password" autocomplete="current-password" required></label>
       <button class="button secondary" type="submit">Conectar catálogo</button>
     </form>`}
    <p class="cell-note" id="graph-erp-status" role="status"></p><ul id="graph-erp-results"></ul>`;
}

async function graphErpLogin(form) {
  const button = form.querySelector("button");
  const status = byId("graph-erp-status");
  button.disabled = true;
  status.textContent = "Conectando…";
  try {
    state.erp.token = await signInErp(state.erp.config, form.email.value, form.password.value);
    if (state.view === "graph") await showGraphErp();
  } catch (error) {
    status.textContent = error.status ? error.message : "Falha de conexão com o Supabase.";
  } finally {
    form.password.value = "";
    button.disabled = false;
  }
}

async function graphErpLookup(button) {
  const status = byId("graph-erp-status");
  const results = byId("graph-erp-results");
  const controller = new AbortController();
  state.erp.request = controller;
  button.disabled = true;
  results.replaceChildren();
  status.textContent = "Consultando catálogo…";
  try {
    const offer = state.offerById.get(state.graph.offerId);
    const { hasKeys, products, stores } = await findErpProducts(
      state.erp.config, state.erp.token, offer, controller.signal);
    if (!status.isConnected) return;
    status.textContent = !hasKeys ? "Esta oferta não tem EAN nem referência pesquisável."
      : !stores ? "Sua conta não tem lojas CCI ou TagPlus vinculadas."
      : !products.length ? "Nenhum resultado por EAN ou referência."
      : "Candidatos do ERP. Confira a peça antes de vincular.";
    results.innerHTML = products.map((product) => `<li><div class="graph-node graph-fact">
      <strong>${display(product.description)}</strong>
      <small>${display(product.store)} · ${display(product.provider === "cci" ? "CCI" : "TagPlus")}</small>
      <small>SKU ${display(product.external_id)} · Encontrado por ${display(product.matchedBy.join(" e "))}</small>
      <small>Estoque ${display(product.stock)} · Custo cadastrado ${display(money(product.cost_price, "BRL"))}</small>
      <small>Sincronizado em ${display(product.synced_at ? date.format(new Date(product.synced_at)) : null)}</small>
    </div></li>`).join("");
  } catch (error) {
    if (controller.signal.aborted || !status.isConnected) return;
    if (error.status === 401) {
      state.erp.token = null;
      await showGraphErp();
      byId("graph-erp-status")?.append("Sessão expirada. Conecte novamente.");
    } else {
      status.textContent = "Não foi possível consultar o catálogo no Supabase.";
    }
  } finally {
    button.disabled = false;
    if (state.erp.request === controller) state.erp.request = null;
  }
}

function renderGraph() {
  content.innerHTML = `<div class="graph-layout">
    <section class="card graph-search" aria-label="Buscar no grafo">
      <div class="toolbar"><label>Buscar oferta<input id="graph-search" type="search"
        value="${display(state.graph.query, "")}" placeholder="Peça, código, fornecedor ou moto"></label></div>
      <p id="graph-result-count" class="cell-note" aria-live="polite"></p>
      <ul id="graph-results"></ul>
    </section>
    <section class="card graph-detail" id="graph-detail" aria-label="Relações da oferta"></section>
  </div>`;
  renderGraphSearch();
  renderGraphDetail();
}

function renderList() {
  const key = state.view;
  if (key === "application") {
    renderApplications();
    return;
  }
  const params = state[key];
  const query = normalize(params.query);
  const review = key === "review";
  const matchesQuery = (fields) => normalize(fields.join(" ")).includes(query);
  const filtered = review ? state.pairs.filter((pair) => {
    const { a, b } = pair.dados.evidencias;
    return inReviewFilter(pair, params.filter) &&
      matchesQuery([...descriptions(pair), a.referencia, b.referencia, a.original.codigo, b.original.codigo, a.marca, b.marca]);
  }) : state.result.ofertas.filter((offer) => (params.filter === "all" || (offer.unidade == null ? params.filter === "missing" : params.filter === "known")) &&
    matchesQuery([offer.descricao_original, vendorName(offer.fornecedor), offer.codigo, offer.marca, offer.aplicacao]));
  params.page = Math.min(params.page, Math.max(0, Math.ceil(filtered.length / pageSize) - 1));
  const current = filtered.slice(params.page * pageSize, (params.page + 1) * pageSize);
  const list = byId("list-results");
  if (!filtered.length) {
    const title = review ? "Nenhum par encontrado" : "Nenhuma oferta encontrada";
    const guidance = review && params.filter !== "all" ? "Use Todos para buscar na fila completa." : "Altere a busca ou o filtro.";
    list.innerHTML = empty(title, guidance);
    return;
  }
  const reviewRows = () => current.map((pair) => {
    const [a, b] = descriptions(pair);
    const { label, summary, blocked } = state.pairChecks.get(pair.id);
    return `<tr><td><strong>${display(a)}</strong><span class="cell-note">${display(b)}</span></td>
      <td><span class="badge ${blocked ? "warning" : ""}">${label}</span><span class="cell-note">${display(summary)}</span></td>
      <td class="num">${percent.format(pair.dados.score_rapidfuzz ?? pair.dados.score)}</td><td class="num"><button class="button secondary" data-pair="${display(pair.id)}">Revisar</button></td></tr>`;
  });
  const offerRows = () => current.map((offer) => `<tr>
    <td><strong>${display(offer.descricao_original)}</strong><span class="cell-note">${display(offer.codigo, "Sem código")} · pág. ${offer.pagina}</span></td>
    <td>${display(vendorName(offer.fornecedor))}</td>
    <td class="num">${display(offer.quantidade_cotada, "—")}</td>
    <td class="num"><strong>${display(money(offer.preco_por_unidade_venda, offer.moeda))}</strong></td>
    <td>${display(offer.unidade, "A confirmar")}</td></tr>`);
  const headings = review ? ["Ofertas do par", "Motivo da revisão", "Semelhança dos nomes", "Ação"]
    : ["Produto / código", "Fornecedor", "Qtd. cotada", "Preço cotado", "Unidade"];
  list.innerHTML = `<div class="table-scroll"><table><thead><tr>${headings.map((heading, index) =>
    `<th scope="col" class="${index === 2 || index === 3 ? "num" : ""}">${heading}</th>`).join("")}</tr></thead>
    <tbody>${(review ? reviewRows() : offerRows()).join("")}</tbody></table></div>${pagination(filtered.length, key)}`;
}

function currentPurchase() {
  if (!state.purchases.has(state.batch.id)) {
    state.purchases.set(state.batch.id, { query: "", lines: new Map(), result: null });
  }
  return state.purchases.get(state.batch.id);
}

function purchaseProductLabel(offer) {
  const names = [offer.codigo, offer.referencia?.toUpperCase()].filter((value, i, all) => value && all.indexOf(value) === i);
  return [offer.descricao_original.replace(/\s+/g, " "), ...names, vendorName(offer.fornecedor)].join(" · ");
}

function fillPurchaseOptions() {
  const purchase = currentPurchase();
  fillOfferOptions(byId("purchase-offer"), purchase.query);
}

function fillOfferOptions(picker, search) {
  const current = picker.value;
  const query = normalize(search);
  const options = state.result.ofertas
    .map((offer) => [offer.item_id, purchaseProductLabel(offer)])
    .filter(([, label]) => normalize(label).includes(query))
    .sort((a, b) => collator.compare(a[1], b[1]));
  picker.replaceChildren(new Option("Selecione uma peça", ""),
    ...options.map(([value, label]) => new Option(label, value)));
  if (options.some(([id]) => id === current)) picker.value = current;
}

function manualStorageKey() {
  return `procurement:pares-manuais:${state.batch.id}`;
}

function currentManualPairs() {
  const key = state.batch.id;
  if (!state.manualPairs.has(key)) {
    let stored = [];
    try {
      const value = JSON.parse(localStorage.getItem(manualStorageKey()) || "[]");
      if (Array.isArray(value)) stored = value;
    } catch {
      // O painel também funciona em uma sessão com armazenamento desativado.
    }
    state.manualPairs.set(key, stored);
  }
  const valid = state.manualPairs.get(key).filter((pair) =>
    pair && state.offerById.has(pair.oferta_a_id) && state.offerById.has(pair.oferta_b_id));
  state.manualPairs.set(key, valid);
  return valid;
}

function saveManualPairs(pairs) {
  state.manualPairs.set(state.batch.id, pairs);
  try { localStorage.setItem(manualStorageKey(), JSON.stringify(pairs)); }
  catch { /* A seleção continua disponível nesta sessão. */ }
}

function manualPairKey(a, b) {
  return [a, b].sort().join(":");
}

function manualVendor(id) {
  const offer = state.offerById.get(id);
  return offer.fornecedor_id || offer.cotacao_id;
}

function manualOfferLabel(offer) {
  return `<strong>${display(offer.descricao_original)}</strong>
    <span class="cell-note">${display(vendorName(offer.fornecedor))} · ${display(offer.referencia?.toUpperCase() || offer.codigo, "Sem código")}
    · ${display(money(offer.preco_por_unidade_venda, offer.moeda))}</span>`;
}

function updateManualCount(count) {
  byId("manual-count").textContent = `${count} ${count === 1 ? "par escolhido" : "pares escolhidos"}`;
  byId("download-manual").disabled = !count;
}

function renderManualRows() {
  const pairs = currentManualPairs();
  updateManualCount(pairs.length);
  const marked = new Map(pairs.map((pair) => [manualPairKey(pair.oferta_a_id, pair.oferta_b_id), pair]));
  const candidates = new Map(marked);
  if (!state.manualOnlyMarked) {
    const suggested = [...state.manualCandidates].sort((a, b) =>
      Number(sameReference(b)) - Number(sameReference(a)) || b.dados.score - a.dados.score);
    for (const pair of suggested) {
      if (manualVendor(pair.item_a_id) === manualVendor(pair.item_b_id)) continue;
      const key = manualPairKey(pair.item_a_id, pair.item_b_id);
      if (!candidates.has(key)) candidates.set(key, { oferta_a_id: pair.item_a_id, oferta_b_id: pair.item_b_id });
    }
  }
  const query = normalize(state.manualQuery);
  byId("manual-rows").innerHTML = [...candidates].map(([key, pair]) => {
    const left = state.offerById.get(pair.oferta_a_id);
    const right = state.offerById.get(pair.oferta_b_id);
    if (!normalize(purchaseProductLabel(left) + " " + purchaseProductLabel(right)).includes(query)) return "";
    const label = `Selecionar par ${left.codigo || left.referencia || left.descricao_original} e ${right.codigo || right.referencia || right.descricao_original}`;
    return `<tr><td><input type="checkbox" data-manual-pair="${key}" aria-label="${display(label)}" ${marked.has(key) ? "checked" : ""}></td>
      <td>${manualOfferLabel(left)}${pair.observacao ? `<span class="cell-note">Observação: ${display(pair.observacao)}</span>` : ""}</td>
      <td>${manualOfferLabel(right)}</td></tr>`;
  }).join("") || '<tr><td colspan="3" class="empty">Nenhum par está visível. Ajuste a busca ou marque um par na tabela.</td></tr>';
}

function renderManualOfferRows(side) {
  const selected = byId(`manual-offer-${side}`).value;
  const query = normalize(byId(`manual-search-${side}`).value);
  const found = state.result.ofertas.filter((offer) => normalize(purchaseProductLabel(offer)).includes(query));
  byId(`manual-items-${side}`).innerHTML = found.map((offer) =>
    `<tr><td><input type="checkbox" data-manual-side="${side}" value="${display(offer.item_id)}"
      aria-label="${display(purchaseProductLabel(offer))}" ${offer.item_id === selected ? "checked" : ""}></td>
      <td>${manualOfferLabel(offer)}</td></tr>`).join("") ||
    '<tr><td colspan="2" class="empty">Nenhuma oferta encontrada.</td></tr>';
}

function renderManualPairs() {
  content.innerHTML = `<section class="card">
    <header class="card-head"><h2 id="manual-count" aria-live="polite"></h2>
      <button type="button" class="button secondary" id="download-manual">${icon("download")}Baixar PDF</button>
    </header>
    <div class="toolbar"><label>Buscar pares<input type="search" id="manual-pair-search" value="${display(state.manualQuery, "")}" placeholder="Código, peça ou fornecedor"></label>
      <label class="manual-check-label"><input type="checkbox" id="manual-only-marked" ${state.manualOnlyMarked ? "checked" : ""}>Só marcados</label></div>
    <div class="table-scroll manual-scroll"><table class="manual-table" aria-label="Pares de ofertas">
      <thead><tr><th scope="col">Incluir</th><th scope="col">Oferta 1</th><th scope="col">Oferta 2</th></tr></thead>
      <tbody id="manual-rows"></tbody></table></div>
  </section>
  <details class="card draft-results" id="manual-custom">
    <summary>Combinar outras ofertas</summary>
    <form id="manual-form" class="manual-form">
      <div class="pair-details">${["a", "b"].map((side) => {
        const number = side === "a" ? 1 : 2;
        return `<fieldset class="pair-offer"><legend>Oferta ${number}</legend>
          <label class="field">Buscar oferta ${number}<input type="search" id="manual-search-${side}" placeholder="Descrição, fornecedor ou código"></label>
          <input type="hidden" id="manual-offer-${side}">
          <div class="table-scroll manual-scroll"><table aria-label="Seleção da oferta ${number}">
            <thead><tr><th scope="col">Escolher</th><th scope="col">Peça</th></tr></thead>
            <tbody id="manual-items-${side}"></tbody></table></div></fieldset>`;
      }).join("")}</div>
      <label class="field">Observação (opcional)<textarea id="manual-note" rows="2" maxlength="500"></textarea></label>
      <div class="manual-actions"><button type="submit" class="button primary" id="manual-add" disabled>Adicionar par</button></div>
    </form>
  </details>`;
  renderManualRows();
  for (const side of ["a", "b"]) renderManualOfferRows(side);
}

function addManualPair() {
  const a = byId("manual-offer-a").value;
  const b = byId("manual-offer-b").value;
  if (!a || !b) return;
  if (manualVendor(a) === manualVendor(b)) {
    notice("Escolha uma oferta de cada fornecedor.", true);
    return;
  }
  const pairs = currentManualPairs();
  if (pairs.some((pair) => manualPairKey(pair.oferta_a_id, pair.oferta_b_id) === manualPairKey(a, b))) {
    notice("Esse par já está na lista.", true);
    return;
  }
  saveManualPairs([...pairs, { oferta_a_id: a, oferta_b_id: b, observacao: byId("manual-note").value.trim() || null }]);
  state.manualOnlyMarked = true;
  state.manualQuery = "";
  notice();
  renderManualPairs();
  byId("manual-custom").open = true;
  byId("manual-search-a").focus();
}

async function downloadManualPairs(button) {
  const pairs = currentManualPairs();
  if (!pairs.length) return;
  busy(true);
  button.disabled = true;
  notice();
  try {
    const path = `/relatorios/${encodeURIComponent(state.batch.id)}/pares-manuais/pdf`;
    const blob = await post(path, { pares: pairs }, (response) => response.blob());
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `pares-manuais-${state.batch.id}.pdf`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    notice(error.message, true);
  } finally {
    button.disabled = false;
    busy(false);
  }
}

function purchaseResult(result) {
  if (!result) return "";
  const comparisons = result.comparacoes.map((row) => `<div class="draft-line">
    <strong>${display(row.produto)}</strong>
    <span class="cell-note">${row.quantidade} × ${display(row.apresentacao)} · ${display(row.referencia, "Sem referência")}</span>
    <ul>${row.ofertas.map((offer, index) => `<li>${display(vendorName(offer.fornecedor))}
      · <strong>${display(money(offer.preco_venda, row.moeda))}</strong>
      ${index === 0 ? `<span class="badge">${row.ofertas.length === 1 ? "Única oferta elegível" : "Menor preço cotado"}</span>` : ""}</li>`).join("")}</ul>
    ${row.economia_na_quantidade == null ? "" : `<span class="cell-note">Diferença para a próxima oferta: ${display(money(row.economia_na_quantidade, row.moeda))} na quantidade pedida.</span>`}</div>`).join("");
  const orders = result.pedidos.map((order) => `<div class="draft-line">
    <strong>${display(vendorName(order.fornecedor))}</strong>
    <span class="cell-note">${display(order.arquivo_pdf)}</span>
    <ul>${order.itens.map((line) => `<li>${line.quantidade} × ${display(line.codigo_pedido, line.produto)}
      · ${display(money(line.subtotal, order.moeda))}
      ${line.estoque_informado == null ? '<span class="badge warning">Confirme disponibilidade</span>' : ""}</li>`).join("")}</ul>
    <strong>Subtotal de peças ${display(money(order.subtotal, order.moeda))}</strong>
    <span class="cell-note">Frete da cotação: ${display(order.frete_informado, "A confirmar")}</span></div>`).join("");
  return `<div class="dashboard draft-results">
    <section class="card"><header class="card-head"><h2>Comparação das ofertas</h2></header>
      ${comparisons || empty("Nenhuma oferta elegível", "Confira as pendências abaixo.")}</section>
    <section class="card"><header class="card-head"><h2>Rascunho por fornecedor</h2></header>
      ${orders || empty("Nenhum rascunho gerado", "É necessário ter quantidade e apresentação confirmadas.")}</section>
  </div>
  ${result.pendencias.length ? `<section class="card draft-results"><header class="card-head"><h2>Pendências da lista</h2></header>
    ${result.pendencias.map((row) => `<div class="draft-line"><strong>${display(row.produto)}</strong>
      <span class="cell-note">${row.quantidade} solicitadas · ${display(row.motivo)}</span></div>`).join("")}</section>` : ""}`;
}

function renderPurchase() {
  const purchase = currentPurchase();
  const lines = Array.from(purchase.lines, ([id, quantity]) => {
    const offer = state.offerById.get(id);
    return `<div class="document"><span class="doc-icon">${icon("boxes")}</span>
      <div><strong>${display(offer.descricao_original)}</strong><span class="filename">${quantity} × ${display(offer.embalagem, "apresentação a confirmar")}</span></div>
      <button type="button" class="text-button" data-remove-purchase="${display(id)}">Remover</button></div>`;
  }).join("");
  content.innerHTML = `<section class="card">
    <form id="purchase-form" class="toolbar purchase-form">
      <label>Buscar peça<input id="purchase-search" type="search" value="${display(purchase.query, "")}" placeholder="Descrição ou referência"></label>
      <label>Peça da lista<select id="purchase-offer" required></select></label>
      <label>Qtd. de venda<input id="purchase-quantity" type="number" min="1" step="1" value="1" required></label>
      <button type="submit" class="button secondary">Adicionar</button>
    </form>
    ${lines || empty("Lista vazia", "Adicione as peças e quantidades que precisa comprar.")}
    <div class="toolbar"><button type="button" class="button primary" data-plan-purchase ${lines ? "" : "disabled"}>Comparar e gerar rascunho</button></div>
    <p class="context-note">Compare o preço cotado por unidade de venda. O frete fica separado para conferência do pedido.</p>
  </section>${purchaseResult(purchase.result)}`;
  fillPurchaseOptions();
}

async function planPurchase(button) {
  const purchase = currentPurchase();
  const items = Array.from(purchase.lines, ([oferta_id, quantidade]) => ({ oferta_id, quantidade }));
  busy(true);
  button.disabled = true;
  notice();
  try {
    purchase.result = await post(route("/planejar"), { itens: items });
    render();
  } catch (error) {
    notice(error.message, true);
  } finally {
    button.disabled = false;
    busy(false);
  }
}

function render() {
  renderBar();
  const reviewCount = byId("nav-count");
  reviewCount.hidden = !state.result;
  reviewCount.textContent = state.pairs.length;
  const applicationCount = byId("application-count");
  applicationCount.hidden = !state.result;
  applicationCount.textContent = state.result?.alternativas_aplicacao?.length || 0;
  const headings = {
    overview: ["Cotações", "Compare os preços dos fornecedores e confira as equivalências."],
    review: ["Revisão de pares", "Confira as ofertas lado a lado e registre sua decisão."],
    application: ["Alternativas por aplicação", "Encontre peças de outras marcas para o mesmo veículo e confira anos e versões."],
    purchase: ["Lista de compra", "Escolha as peças, informe as quantidades e compare os fornecedores."],
    manual: ["Pares manuais", "Escolha os pares que você identificou e compartilhe a comparação em PDF."],
    offers: ["Ofertas", "Consulte as linhas extraídas, os preços cotados e as unidades de venda."],
    graph: ["Grafo de conhecimento", "Explore como as ofertas se ligam às peças do catálogo e às aplicações das motos."],
  };
  const [title, description] = headings[state.view];
  byId("page-title").textContent = title;
  byId("page-description").textContent = description;
  document.querySelectorAll(".navigation button").forEach((button) => {
    if (button.dataset.view === state.view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  if (!state.result) {
    content.innerHTML = '<section class="card">' + empty("Nenhum lote aberto", "Use Nova cotação para enviar os PDFs.") + "</section>";
    return;
  }
  if (state.view === "overview") {
    content.innerHTML = overview();
    return;
  }
  if (state.view === "purchase") {
    renderPurchase();
    return;
  }
  if (state.view === "manual") {
    renderManualPairs();
    return;
  }
  if (state.view === "graph") {
    renderGraph();
    return;
  }
  const params = state[state.view];
  if (state.view === "application") {
    content.innerHTML = `<section class="card">
      <div class="toolbar"><label>Buscar alternativas<input id="search" type="search" value="${display(params.query, "")}" placeholder="Peça, veículo ou código"></label></div>
      <p class="application-note">Confirme a versão da moto, o código e a apresentação com o fornecedor. Os valores são os preços cotados, antes de ajustes de frete.</p>
      <div id="list-results"></div></section>`;
    renderList();
    return;
  }
  const review = state.view === "review";
  const options = [["all", "Todas as unidades"], ["missing", "Unidade a confirmar"], ["known", "Unidade preenchida"]];
  content.innerHTML = `<section class="card">
    ${review ? reviewFilterBar() : ""}
    <div class="toolbar"><label>Buscar ${review ? "pares" : "ofertas"}<input id="search" type="search" value="${display(params.query, "")}" placeholder="Produto, marca ou código"></label>
    ${review ? "" : `<label>Filtrar por<select id="filter">${options.map(([value, label]) =>
      `<option value="${value}" ${value === params.filter ? "selected" : ""}>${label}</option>`).join("")}</select></label>`}</div>
    <div id="list-results"></div></section>`;
  renderList();
}

function showUpload() {
  showDialog("Nova cotação", `<p>Selecione os PDFs dos fornecedores que você quer comparar.</p>
    <form class="dialog-form" id="upload-form">
      <label class="drop-area">${icon("upload")}<strong>Selecionar PDFs</strong><span>Você também pode arrastar os arquivos aqui.</span>
        <input type="file" aria-label="Selecionar PDFs" multiple accept=".pdf,application/pdf"></label>
      <ul class="file-list" hidden></ul><p class="field-error" role="alert" hidden></p>
      <div class="dialog-actions"><button type="submit" class="button primary" disabled>Enviar e processar</button></div>
    </form>`);
  const form = byId("upload-form");
  const picker = form.querySelector("input");
  const drop = form.querySelector(".drop-area");
  const list = form.querySelector(".file-list");
  const submit = form.querySelector("button");
  let files = [];

  function selectFiles(selected) {
    const next = Array.from(selected);
    const invalid = next.length > 20 || next.some((file) => !/\.pdf$/i.test(file.name));
    files = invalid ? [] : next;
    form.querySelector(".field-error").hidden = !invalid;
    if (invalid) dialogError(new Error("Selecione até 20 arquivos PDF."));
    list.hidden = files.length === 0;
    list.innerHTML = files.map((file) => `<li>${display(file.name)}</li>`).join("");
    submit.disabled = files.length === 0;
  }
  picker.addEventListener("change", () => selectFiles(picker.files));
  drop.addEventListener("dragover", (event) => {
    event.preventDefault();
    if (!state.busy) drop.classList.add("dragging");
  });
  drop.addEventListener("dragleave", () => drop.classList.remove("dragging"));
  drop.addEventListener("drop", (event) => {
    event.preventDefault();
    drop.classList.remove("dragging");
    if (!state.busy) selectFiles(event.dataTransfer.files);
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!files.length || state.busy) return;
    busy(true);
    submit.textContent = "Enviando PDFs…";
    form.querySelector(".field-error").hidden = true;
    let uploaded;
    try {
      const fields = new FormData();
      for (const file of files) fields.append("arquivos", file);
      uploaded = await api("/cotacoes/upload", { method: "POST", body: fields });
      dialog.close();
      state.view = "overview";
      notice("PDFs enviados. Processando o lote…");
      await openBatch(uploaded.id, uploaded);
      await processBatch();
    } catch (error) {
      if (!uploaded) {
        dialogError(error);
      } else {
        if (state.batch?.id !== uploaded.id) {
          rememberBatch(uploaded);
          state.result = null;
          state.pairs = [];
          render();
        }
        notice(`Os PDFs foram salvos. ${error.message}`, true);
      }
    } finally {
      busy(false);
      submit.textContent = "Enviar e processar";
    }
  });
}

async function processBatch() {
  const updated = await post(route("/processar"), {});
  await openBatch(updated.id, updated);
  notice(updated.status === "PROCESSADA" ? "Lote processado." : "O lote tem arquivos com pendências na extração.");
}

function showUnits(quote) {
  const missing = quoteOffers(quote).filter((offer) => missingUnit(quote, offer));
  const lines = missing.length === 1 ? "1 linha" : `${missing.length} linhas`;
  showDialog("Confirmar unidades de venda", `<p>Registre como unidade apenas as linhas confirmadas pelo fornecedor.</p>
    <form id="units-form" class="dialog-form">
      <p><strong>${display(vendorName(quote.termos.fornecedor))}</strong> · ${lines} com unidade a confirmar</p>
      <label><input type="checkbox" required> Confirmo que o preço dessas linhas é por unidade de venda.</label>
      <p class="field-error" role="alert" hidden></p>
      <div class="dialog-actions"><button type="submit" class="button primary">Salvar e reprocessar</button></div>
    </form>`);
  byId("units-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (state.busy) return;
    busy(true);
    let saved = false;
    try {
      const mapping = structuredClone(quote.mapeamento);
      for (const offer of missing) {
        const key = `${offer.pagina}:${offer.linha}`;
        mapping.correcoes[key] = { ...mapping.correcoes[key], unidade: "UN" };
      }
      await post(`/cotacoes/${encodeURIComponent(quote.id)}/mapeamento`, mapping);
      saved = true;
      await openBatch(state.batch.id);
      await processBatch();
      dialog.close();
      notice(`Unidade registrada em ${lines}. Lote processado novamente.`);
    } catch (error) {
      if (saved) {
        dialog.close();
        notice(`As unidades foram salvas. ${error.message}`, true);
      } else dialogError(error);
    } finally {
      busy(false);
    }
  });
}

function pairOffer(item, offer, title) {
  const description = item.original.descricao;
  const reference = item.referencia?.toLocaleUpperCase("pt-BR");
  return `<section class="pair-offer"><h3>${display(title)}</h3><p>${display(description)}</p>
    <dl class="pair-facts">
      <dt>Marca</dt><dd>${display(item.marca && labelCase(item.marca))}</dd>
      <dt>Ref. fabricante</dt><dd>${display(reference)}</dd>
      <dt>Embalagem</dt><dd>${display(item.embalagem, "A confirmar")}</dd>
    </dl>
    <span class="offer-price">${display(money(item.preco_original, offer?.moeda))}</span>
    <span class="cell-note">Pág. ${item.original.page} · linha ${item.original.row}${item.original.aplicacao ? " · " + display(item.original.aplicacao) : ""}</span></section>`;
}

const saleFields = new Set(["unidade_padronizada", "embalagem", "quantidade_por_embalagem"]);

function presentationToConfirm(pair, offerA, offerB) {
  const { a, b, divergencias } = pair.dados.evidencias;
  if (!sameReference(pair) || !offerA || !offerB || offerA.item_canonico || offerB.item_canonico) return null;
  const packs = [a.embalagem, b.embalagem];
  const presentation = packs.find((pack) => ["jogo", "kit", "par"].includes(pack));
  if (!presentation || packs.some((pack) => pack && pack !== "avulso" && pack !== presentation)) return null;
  const knownContent = [a, b].every((item) => item.unidade_padronizada != null && item.quantidade_por_embalagem != null);
  if (packs.every((pack) => pack === presentation) && knownContent &&
      (divergencias.unidade_padronizada || divergencias.quantidade_por_embalagem)) return null;
  return Object.keys(divergencias).some((key) => saleFields.has(key)) ? presentation : null;
}

function showPair(pair) {
  const { a, b, divergencias } = pair.dados.evidencias;
  const { offerA, offerB, presentation, blocked, label } = state.pairChecks.get(pair.id);
  const comparison = Object.entries(divergencias).map(([key, difference]) =>
    `<li><strong>${display(attributes[key] || key.replaceAll("_", " "))}</strong> · ${display(difference.a)} × ${display(difference.b)}</li>`).join("");
  const confirmation = presentation && !blocked ? `<label class="presentation-confirmation">
    <input type="checkbox" name="apresentacao">
    <span><strong>Mesmo ${display(presentation)} completo</strong>
    <span>Confirmo que as duas ofertas são do mesmo ${display(presentation)} e que cada preço é por um ${display(presentation)} completo.</span></span>
  </label>` : "";
  showDialog("Revisar par", `<span class="badge ${blocked ? "warning" : ""}">${label}</span>
    <div class="pair-details">${pairOffer(a, offerA, offerA ? vendorName(offerA.fornecedor) : "Oferta de outro lote")}
    ${pairOffer(b, offerB, offerB ? vendorName(offerB.fornecedor) : "Oferta de outro lote")}</div>
    <p><strong>${comparison ? "Confira estes dados antes de decidir" : display(pair.dados.justificativa)}</strong></p>
    ${comparison ? `<ul class="differences">${comparison}</ul>` : ""}
    <form id="pair-form" class="dialog-form">
      ${confirmation}
      ${blocked ? '<p class="field-error">Há informações incompatíveis neste par. Confira as ofertas antes de registrar a decisão.</p>' : ""}
      <label class="field">Nome de quem revisa<input name="revisor" required maxlength="240" autocomplete="name"></label>
      <label class="field">Observação (opcional)<textarea name="nota" rows="2" placeholder="Ex.: confirmação do fornecedor"></textarea></label>
      <p class="field-error" role="alert" hidden></p>
      <div class="dialog-actions"><button type="submit" name="decisao" value="rejeitar" class="button secondary">Rejeitar par</button>
        <button type="submit" name="decisao" value="aprovar" class="button primary">Aprovar par</button></div>
    </form>`);
  const form = byId("pair-form");
  const checkbox = form.elements.namedItem("apresentacao");
  const approval = form.querySelector('[value="aprovar"]');
  function updateApproval() {
    approval.disabled = blocked || Boolean(checkbox && !checkbox.checked);
    approval.textContent = checkbox?.checked ? "Confirmar e aprovar" : "Aprovar par";
  }
  checkbox?.addEventListener("change", updateApproval);
  updateApproval();
  form.revisor.value = sessionStorage.getItem("procurement-reviewer") || "";
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (state.busy || !event.submitter?.value) return;
    const fields = new FormData(form, event.submitter);
    const reviewer = fields.get("revisor").trim();
    if (!reviewer) {
      dialogError(new Error("Informe seu nome para registrar a decisão."));
      return;
    }
    busy(true);
    let saved = false;
    try {
      await post(`/matching/${encodeURIComponent(pair.id)}/revisar`, {
        decisao: fields.get("decisao"), revisado_por: reviewer, nota: fields.get("nota").trim() || null,
        apresentacao_confirmada: fields.get("decisao") === "aprovar" && fields.has("apresentacao") ? presentation : null,
      });
      saved = true;
      sessionStorage.setItem("procurement-reviewer", reviewer);
      dialog.close();
      await openBatch(state.batch.id);
      notice(fields.get("decisao") === "aprovar" ? "Par aprovado." : "Par rejeitado.");
    } catch (error) {
      if (saved) notice(`A decisão foi salva. ${error.message}`, true);
      else dialogError(error);
    } finally {
      busy(false);
      updateApproval();
    }
  });
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button || state.busy) return;
  if (button.dataset.view) {
    state.erp.request?.abort();
    state.view = button.dataset.view;
    render();
  } else if (button.dataset.graphOffer && state.offerById.has(button.dataset.graphOffer)) {
    state.graph.offerId = button.dataset.graphOffer;
    byId("graph-results").querySelectorAll("[data-graph-offer]").forEach((node) =>
      node.setAttribute("aria-pressed", String(node.dataset.graphOffer === state.graph.offerId)));
    renderGraphDetail();
    byId("graph-root").focus();
  } else if (button.dataset.graphSupplier) {
    state.graph.query = button.dataset.graphSupplier;
    byId("graph-search").value = state.graph.query;
    renderGraphSearch();
    byId("graph-search").focus();
  } else if (button.id === "graph-erp-lookup") {
    graphErpLookup(button);
  } else if (button.id === "graph-erp-disconnect") {
    state.erp.request?.abort();
    state.erp.token = null;
    showGraphErp();
  } else if (button.hasAttribute("data-plan-purchase")) {
    planPurchase(button);
  } else if (button.id === "download-manual") {
    downloadManualPairs(button);
  } else if (button.dataset.removePurchase) {
    const purchase = currentPurchase();
    purchase.lines.delete(button.dataset.removePurchase);
    purchase.result = null;
    renderPurchase();
  } else if (button.dataset.reviewFilter) {
    state.review.filter = button.dataset.reviewFilter;
    state.review.page = 0;
    document.querySelectorAll("[data-review-filter]").forEach((filter) =>
      filter.setAttribute("aria-pressed", filter === button ? "true" : "false"));
    renderList();
  } else if (button.dataset.pair) {
    const pair = state.pairs.find((row) => row.id === button.dataset.pair);
    if (pair) showPair(pair);
  } else if (button.dataset.units) {
    const quote = state.batch.cotacoes.find((row) => row.id === button.dataset.units);
    if (quote) showUnits(quote);
  } else if (button.dataset.page) {
    const key = state.view;
    state[key].page += Number(button.dataset.page);
    renderList();
    byId("list-results").querySelector(`[data-page="${button.dataset.page}"]:not(:disabled)`)?.focus();
  }
});
content.addEventListener("input", (event) => {
  if (event.target.id === "graph-search") {
    state.graph.query = event.target.value;
    renderGraphSearch();
    return;
  }
  if (event.target.id === "manual-pair-search") {
    state.manualQuery = event.target.value;
    renderManualRows();
    return;
  }
  if (event.target.id === "manual-search-a" || event.target.id === "manual-search-b") {
    renderManualOfferRows(event.target.id.slice(-1));
    return;
  }
  if (event.target.id === "purchase-search") {
    currentPurchase().query = event.target.value;
    fillPurchaseOptions();
    return;
  }
  if (event.target.id !== "search") return;
  state[state.view].query = event.target.value;
  state[state.view].page = 0;
  renderList();
});
content.addEventListener("submit", (event) => {
  if (event.target.id === "graph-erp-login") {
    event.preventDefault();
    graphErpLogin(event.target);
    return;
  }
  if (event.target.id === "manual-form") {
    event.preventDefault();
    if (!state.busy) addManualPair();
    return;
  }
  if (event.target.id !== "purchase-form") return;
  event.preventDefault();
  if (state.busy) return;
  const id = byId("purchase-offer").value;
  const quantity = byId("purchase-quantity").valueAsNumber;
  if (!id || !Number.isSafeInteger(quantity) || quantity <= 0) return;
  const purchase = currentPurchase();
  const anchor = state.offerById.get(id);
  if (anchor.item_canonico) {
    for (const prior of purchase.lines.keys()) {
      if (state.offerById.get(prior)?.item_canonico === anchor.item_canonico) purchase.lines.delete(prior);
    }
  }
  purchase.lines.set(id, quantity);
  purchase.query = "";
  purchase.result = null;
  renderPurchase();
});
content.addEventListener("change", (event) => {
  const field = event.target;
  if (field.id === "manual-only-marked") {
    state.manualOnlyMarked = field.checked;
    renderManualRows();
    return;
  }
  if (field.dataset.manualPair) {
    const key = field.dataset.manualPair;
    const others = currentManualPairs().filter((pair) => manualPairKey(pair.oferta_a_id, pair.oferta_b_id) !== key);
    if (field.checked) {
      const [left, right] = key.split(":");
      others.push({ oferta_a_id: left, oferta_b_id: right, observacao: null });
    }
    saveManualPairs(others);
    if (state.manualOnlyMarked) renderManualRows();
    else updateManualCount(others.length);
    return;
  }
  if (field.dataset.manualSide) {
    const side = field.dataset.manualSide;
    byId(`manual-offer-${side}`).value = field.checked ? field.value : "";
    if (field.checked) {
      byId(`manual-items-${side}`).querySelectorAll("input:checked").forEach((input) => {
        if (input !== field) input.checked = false;
      });
    }
    byId("manual-add").disabled = !byId("manual-offer-a").value || !byId("manual-offer-b").value;
    return;
  }
  if (field.id !== "filter") return;
  state[state.view].filter = event.target.value;
  state[state.view].page = 0;
  renderList();
});
byId("new-batch").addEventListener("click", showUpload);
byId("close-dialog").addEventListener("click", () => dialog.close());
dialog.addEventListener("cancel", (event) => { if (state.busy) event.preventDefault(); });
byId("process").addEventListener("click", async () => {
  busy(true);
  notice("Processando o lote…");
  try { await processBatch(); }
  catch (error) { notice(error.message, true); }
  finally { busy(false); }
});
byId("batch-picker").addEventListener("change", async (event) => {
  const key = event.currentTarget.value;
  busy(true);
  notice();
  state.review = { query: "", filter: "priority", page: 0 };
  state.offers = { query: "", filter: "all", page: 0 };
  state.application = { query: "", page: 0 };
  try { await openBatch(key); }
  catch (error) { notice(error.message, true); }
  finally { busy(false); }
});

async function start() {
  busy(true);
  try {
    state.batches = await api("/cotacoes");
    const selected = new URL(location.href).searchParams.get("lote");
    const key = state.batches.find((entry) => entry.id === selected)?.id ?? state.batches[0]?.id;
    if (key) await openBatch(key);
    else render();
  } catch (error) {
    render();
    notice(error.message, true);
  } finally {
    content.setAttribute("aria-busy", "false");
    busy(false);
  }
}

start();

