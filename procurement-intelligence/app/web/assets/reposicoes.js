const base = "/api/reposicoes";
const status = document.querySelector("#status");
const queue = document.querySelector("#queue");
const panel = document.querySelector("#request");
const newRequest = document.querySelector("#new-request");
const requestForm = document.querySelector("#request-form");
const supplierRegister = document.querySelector("#supplier-register");
const supplierForm = document.querySelector("#supplier-form");
const dateFormat = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" });

const stages = {
  recebida: "Solicitação recebida",
  em_cotacao: "Em cotação",
  proposta_pronta: "Proposta pronta",
  aprovada: "Compra aprovada",
  confirmada: "Pedidos confirmados",
  entregue: "Entrega registrada",
};
const events = {
  receber_solicitacao: "Solicitação registrada",
  iniciar_cotacao: "Cotação iniciada",
  iniciar_rodada: "Rodada autorizada",
  preparar_solicitacoes: "Solicitações preparadas",
  registrar_envio_cotacao: "Envio manual registrado",
  registrar_sem_oferta: "Retorno sem oferta registrado",
  registrar_pdf_cotacao: "PDF de cotação registrado",
  complementar_cotacao: "Cotação complementada",
  corrigir_pdf_cotacao: "Cotação corrigida",
  corrigir_sem_oferta: "Retorno corrigido para sem oferta",
  encerrar_rodada: "Encerramento antecipado registrado",
  finalizar_sem_ofertas: "Rodada concluída sem cotações",
  registrar_contato: "Contato com fornecedor",
  salvar_proposta: "Proposta preparada",
  reabrir_cotacao: "Cotação reaberta",
  invalidar_aprovacao: "Aprovação invalidada",
  aprovar_proposta: "Aprovação registrada",
  confirmar_pedidos: "Pedidos confirmados",
  registrar_divergencia: "Divergência registrada",
  resolver_divergencia: "Divergência resolvida",
  registrar_entrega: "Entrega registrada",
};
const actions = {
  recebida: [
    ["iniciar_cotacao", "Iniciar cotação", "Fornecedores que serão consultados (opcional)", false],
  ],
  em_cotacao: [
    ["registrar_contato", "Registrar contato", "Fornecedor e resumo da solicitação, resposta ou negociação"],
  ],
  proposta_pronta: [
    ["reabrir_cotacao", "Reabrir cotação", "Motivo para retirar a proposta da aprovação"],
    ["registrar_contato", "Registrar contato", "Fornecedor e resumo do que foi combinado"],
  ],
  aprovada: [
    ["confirmar_pedidos", "Registrar confirmação dos pedidos", "Fornecedores, números dos pedidos e prazos confirmados"],
    ["invalidar_aprovacao", "Invalidar aprovação e reabrir cotação", "Motivo para invalidar a aprovação registrada"],
    ["registrar_contato", "Registrar contato", "Fornecedor e resumo do que foi combinado"],
  ],
  confirmada: [
    ["registrar_entrega", "Registrar entrega completa", "Data, pedidos recebidos e conferência final"],
    ["registrar_divergencia", "Registrar divergência", "Descreva o problema e o que falta resolver"],
    ["registrar_contato", "Registrar contato", "Fornecedor e detalhes de acompanhamento ou entrega parcial. Use Registrar divergência para problemas a resolver."],
  ],
};

let requests = [];
let suppliers = [];
let requestToken = requestId();
let submitting = false;
const editedForms = new WeakSet();
const savedDrafts = new Map();

function requestId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  // A rede interna pode servir a página sem HTTPS.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function showMessage(node, text, error = false) {
  node.textContent = text;
  node.classList.toggle("error", error);
  node.hidden = !text;
}

async function api(path, options = {}) {
  const response = await fetch(base + path, { cache: "no-store", ...options });
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    const error = new Error(typeof data?.detail === "string" ? data.detail : "Não foi possível concluir. Confira os dados e tente novamente.");
    error.status = response.status;
    throw error;
  }
  return data;
}

function post(path, json) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(json),
  });
}

function updatedStateLink(id) {
  const url = new URL(location.href);
  url.searchParams.set("id", id);
  const link = element("a", "Consultar estado atualizado em outra aba", "text-button");
  link.href = url.pathname + url.search;
  link.target = "_blank";
  link.rel = "noopener";
  return link;
}

function rememberRequest(request) {
  requests = [request, ...requests.filter((row) => row.id !== request.id)];
}

function activeDrafts() {
  return [...panel.querySelectorAll("form[data-draft-key]")].filter((form) => editedForms.has(form));
}

function restoreDraft(form, data) {
  // Recria primeiro as listas do upload que dependem dos arquivos selecionados.
  for (const input of form.querySelectorAll("input[type=file]")) {
    const files = data.getAll(input.name).filter((value) => value instanceof File && value.name);
    if (!files.length) continue;
    try {
      const transfer = new DataTransfer();
      for (const file of files) transfer.items.add(file);
      input.files = transfer.files;
      if (input.files.length !== files.length) return false;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    } catch {
      return false;
    }
  }
  for (const name of new Set(data.keys())) {
    const values = data.getAll(name);
    const controls = [...form.elements].filter((control) => control.name === name);
    if (!controls.length && values.some((value) => typeof value === "string" ? value : value.name)) return false;
    if (controls[0]?.type === "file") continue;
    if (controls[0]?.type === "checkbox" || controls[0]?.type === "radio") {
      if (values.some((value) => !controls.some((control) => control.value === value))) return false;
      for (const control of controls) control.checked = values.includes(control.value);
      continue;
    }
    for (const [index, value] of values.entries()) {
      const control = controls[index];
      if (!control && value) return false;
      if (control) {
        control.value = value;
        if (control.value !== value) return false;
      }
    }
  }
  return true;
}

function recoverDraft(requestId, form) {
  let recovery = savedDrafts.get(requestId);
  if (!recovery) {
    recovery = card("Rascunhos para recuperar");
    recovery.append(element("p", "Confira os campos e arquivos destes rascunhos antes de usá-los em outra ação.", "context-note"));
    savedDrafts.set(requestId, recovery);
  }
  const label = form.closest("details")?.querySelector("summary")?.textContent || "Rascunho";
  const item = detailsBlock(label);
  item.open = true;
  delete form.dataset.draftKey;
  form.querySelector("button[type=submit]").disabled = true;
  item.append(form);
  recovery.append(item);
  if (!panel.contains(recovery)) panel.append(recovery);
}

async function reconcileDrafts(id, control) {
  if (submitting) return;
  submitting = true;
  control.disabled = true;
  const buttons = [...document.querySelectorAll("form button[type=submit]:enabled")];
  for (const button of buttons) button.disabled = true;
  try {
    const latest = await api("/" + encodeURIComponent(id));
    const drafts = activeDrafts().map((form) => ({ form, key: form.dataset.draftKey, data: new FormData(form) }));
    showRequest(latest, true);
    const available = new Map([...panel.querySelectorAll("form[data-draft-key]")].map((form) => [form.dataset.draftKey, form]));
    let kept = 0;
    for (const draft of drafts) {
      const form = available.get(draft.key);
      if (form && restoreDraft(form, draft.data)) {
        editedForms.add(form);
        for (let block = form.closest("details"); block && panel.contains(block); block = block.parentElement.closest("details")) {
          block.open = true;
        }
      } else {
        if (form) {
          form.reset();
          for (const input of form.querySelectorAll("input[type=file]")) input.dispatchEvent(new Event("change", { bubbles: true }));
          editedForms.delete(form);
        }
        recoverDraft(id, draft.form);
        kept += 1;
      }
    }
    showMessage(status, kept ? "Estado atualizado. Confira também os rascunhos para recuperar." :
      "Estado atualizado. Você pode conferir e enviar os rascunhos.");
  } catch (error) {
    showMessage(status, error.message, true);
    appendVersionOptions(status, id);
  } finally {
    submitting = false;
    control.disabled = false;
    for (const button of buttons) {
      if (button.closest("form")?.dataset.draftKey || !panel.contains(button)) button.disabled = false;
    }
  }
}

function appendVersionOptions(node, id) {
  const selected = new URLSearchParams(location.search).get("id");
  if (selected === id) {
    const button = element("button", "Atualizar nesta aba e manter rascunhos", "button secondary");
    button.type = "button";
    button.addEventListener("click", () => reconcileDrafts(id, button));
    node.append(document.createTextNode(" "), button);
  }
  node.append(document.createTextNode(" "), updatedStateLink(id));
}

function setupForm(form, pending, send, complete, registered) {
  const message = form.querySelector("[role=status]");
  const button = form.querySelector("button[type=submit]");
  for (const type of ["input", "change"]) form.addEventListener(type, () => editedForms.add(form));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submitting || button.disabled) return;
    submitting = true;
    const fields = new FormData(form);
    const buttons = [...document.querySelectorAll("form button[type=submit]:enabled")];
    for (const control of buttons) control.disabled = true;
    let preserve = false;
    form.setAttribute("aria-busy", "true");
    showMessage(message, pending);
    try {
      const result = await send(fields);
      showMessage(message, "");
      editedForms.delete(form);
      complete?.();
      if (registered) {
        registered(result);
      } else if (activeDrafts().some((other) => other !== form)) {
        preserve = true;
        form.reset();
        rememberRequest(result);
        renderQueue(new URLSearchParams(location.search).get("id"));
        showMessage(status, "Alteração registrada. Os outros formulários desta aba continuam preenchidos.");
        appendVersionOptions(status, result.id);
      } else {
        showRequest(result, true);
        showMessage(status, "Reposição atualizada.");
      }
    } catch (error) {
      showMessage(message, error.message, true);
      const id = new URLSearchParams(location.search).get("id");
      if (error.status === 409 && id) {
        appendVersionOptions(message, id);
      }
    } finally {
      submitting = false;
      for (const control of buttons) {
        if (!preserve || control !== button || !panel.contains(form)) control.disabled = false;
      }
      form.removeAttribute("aria-busy");
    }
  });
}

function submitControls(form, title) {
  const message = element("p", "", "message");
  message.setAttribute("role", "status");
  message.hidden = true;
  const button = element("button", title, "button primary");
  button.type = "submit";
  form.append(button, message);
}

function field(caption, name, options = {}) {
  const { area = false, maxLength = 150, required = true } = options;
  const label = element("label", caption, "field");
  const control = element(area ? "textarea" : "input");
  control.name = name;
  control.maxLength = maxLength;
  control.required = required;
  if (area) control.rows = 3;
  label.append(control);
  return label;
}

function checkbox(caption, name) {
  const label = element("label", "", "check-field");
  const input = element("input");
  input.type = "checkbox";
  input.name = name;
  input.required = true;
  label.append(input, element("span", caption));
  return label;
}

function supplierRegisterLink() {
  const link = element("a", "Cadastrar fornecedor", "text-button");
  link.href = "#supplier-register";
  link.addEventListener("click", (event) => {
    event.preventDefault();
    supplierRegister.open = true;
    supplierForm.elements.nome.focus();
  });
  return link;
}

function detailsBlock(title) {
  const block = element("details", "", "card");
  block.append(element("summary", title, "card-head"));
  return block;
}

function card(title, level = "h2") {
  const block = element("section", "", "card");
  const header = element("header", "", "card-head");
  header.append(element(level, title));
  block.append(header);
  return block;
}

function badge(stage) {
  return element("span", stages[stage], "badge" + (stage === "proposta_pronta" ? " warning" : ""));
}

function renderQueue(selected) {
  queue.replaceChildren();
  if (!requests.length) queue.append(element("p", "As solicitações registradas aparecem aqui.", "empty"));
  for (const request of requests) {
    const link = element("a", "", "queue-link");
    link.href = "?id=" + request.id;
    if (request.id === selected) link.setAttribute("aria-current", "page");
    link.append(element("strong", request.loja), badge(request.status),
      element("span", "Atualizada em " + dateFormat.format(new Date(request.atualizado_em)), "meta"));
    queue.append(link);
  }
}

function money(amount, currency) {
  try {
    return new Intl.NumberFormat("pt-BR", { style: "currency", currency }).format(amount);
  } catch {
    return amount + " " + currency;
  }
}

function formatCnpj(cnpj) {
  return cnpj.replace(/^(.{2})(.{3})(.{3})(.{4})(.{2})$/, "$1.$2.$3/$4-$5");
}

function supplierSelects() {
  for (const select of document.querySelectorAll("select[name=fornecedores_cnpj]")) {
    const selected = select.value;
    const initial = element("option", suppliers.length ? "Selecione um fornecedor" : "Cadastre um fornecedor primeiro");
    initial.value = "";
    select.replaceChildren(initial);
    for (const supplier of suppliers) {
      const option = element("option", supplier.nome + " · " + formatCnpj(supplier.cnpj));
      option.value = supplier.cnpj;
      select.append(option);
    }
    select.value = selected;
  }
}

function roundSupplierOptions() {
  for (const list of document.querySelectorAll(".round-suppliers")) {
    const checked = new Set([...list.querySelectorAll("input:checked")].map((control) => control.value));
    list.replaceChildren(element("legend", "Fornecedores para consultar"));
    if (!suppliers.length) list.append(element("p", "Cadastre pelo menos um fornecedor para abrir a rodada.", "meta"));
    for (const supplier of suppliers) {
      const label = checkbox(supplier.nome + " · " + formatCnpj(supplier.cnpj), "fornecedores_cnpj");
      const control = label.querySelector("input");
      control.required = false;
      control.value = supplier.cnpj;
      control.checked = checked.has(supplier.cnpj);
      list.append(label);
    }
  }
}

function sourceLink(request, proposal, source) {
  const cnpj = source.fornecedor_cnpj ? " · " + formatCnpj(source.fornecedor_cnpj) : "";
  const link = element("a", source.fornecedor + cnpj + " · " + source.arquivo_pdf, "text-button");
  link.href = `${base}/${request.id}/propostas/${proposal.id}/fontes/${source.id}`;
  link.download = source.arquivo_pdf;
  return link;
}

function proofPages(evidence) {
  const pages = evidence?.paginas || (evidence?.pagina ? [evidence.pagina] : []);
  if (!pages.length) return "";
  return "CNPJ conferido " + (pages.length === 1 ? "na página " : "nas páginas ") + pages.join(", ");
}

function supplierOrder(request, proposal, order) {
  const block = card(order.fornecedor, "h3");
  if (order.fornecedor_cnpj) block.querySelector("header").append(element("span", formatCnpj(order.fornecedor_cnpj), "meta"));
  const matchingSources = proposal.fontes.filter((source) =>
    source.arquivo_pdf === order.arquivo_pdf && (order.fornecedor_cnpj ?
      source.fornecedor_cnpj === order.fornecedor_cnpj : source.fornecedor === order.fornecedor),
  );
  if (matchingSources.length === 1) {
    const link = element("p", "", "context-note");
    link.append(sourceLink(request, proposal, matchingSources[0]));
    block.append(link);
  }
  const scroll = element("div", "", "table-scroll");
  const table = element("table");
  const heading = table.createTHead().insertRow();
  for (const label of ["Peça e evidência", "Qtd.", "Subtotal cotado"]) {
    const cell = element("th", label);
    cell.scope = "col";
    heading.append(cell);
  }
  const rows = table.createTBody();
  for (const item of order.itens) {
    const row = rows.insertRow();
    const description = row.insertCell();
    description.append(element("strong", item.descricao));
    if (item.descricao_pedido !== item.descricao) {
      description.append(element("span", "Pedido: " + item.descricao_pedido, "cell-note"));
    }
    if (item.codigo_pedido) description.append(element("span", "Código " + item.codigo_pedido, "cell-note"));
    description.append(element("span", `${order.arquivo_pdf} · página ${item.pagina}, linha ${item.linha}`, "cell-note"));
    const reasons = element("details");
    reasons.append(element("summary", "Conferência técnica", "text-button"));
    const list = element("ul");
    for (const reason of item.justificativas) list.append(element("li", reason));
    reasons.append(list);
    description.append(reasons);
    const quantity = row.insertCell();
    quantity.textContent = item.quantidade;
    quantity.append(element("span", item.apresentacao, "cell-note"));
    const subtotal = row.insertCell();
    subtotal.textContent = money(item.subtotal, order.moeda);
    subtotal.append(element("span", money(item.preco_unitario, order.moeda) + " por apresentação", "cell-note"));
  }
  scroll.append(table);
  block.append(scroll, element("p", "Subtotal das peças: " + money(order.subtotal, order.moeda), "context-note"));
  if (order.frete_informado) block.append(element("p", "Frete informado: " + order.frete_informado, "context-note"));
  return block;
}

function listSection(title, values) {
  const section = element("section");
  const list = element("ul");
  for (const value of values) list.append(element("li", value));
  section.append(element("h3", title), list);
  return section;
}

function proposalBody(request, proposal) {
  const body = element("div", "", "proposal-content");
  const { pedidos, pendencias, avisos, totais_pecas, fornecedores_sem_retorno = [] } = proposal.relatorio;
  const totals = Object.entries(totais_pecas).map(([currency, subtotal]) => money(subtotal, currency)).join(" + ");
  body.append(element("p", "Referência da proposta: " + proposal.id, "meta"));
  body.append(element("p", totals ? "Subtotal cotado das peças: " + totals : "Nenhuma peça elegível nesta proposta.", "message"));
  body.append(element("p", "A seleção usa o preço cotado das peças. Confira frete, impostos, pedido mínimo, validade, estoque e prazo antes de registrar a aprovação.", "meta"));
  for (const order of pedidos) body.append(supplierOrder(request, proposal, order));
  if (fornecedores_sem_retorno.length) body.append(listSection("Fornecedores sem retorno no encerramento",
    fornecedores_sem_retorno.map((supplier) => supplier.fornecedor + " · " + formatCnpj(supplier.fornecedor_cnpj))));
  if (pendencias.length) body.append(listSection("Itens pendentes · fora da compra", pendencias.map(
    (item) => `${item.quantidade} × ${item.descricao}. ${item.motivo}`,
  )));
  if (avisos.length) body.append(listSection("Avisos da análise", avisos));
  const sources = element("section");
  const files = element("ul");
  for (const source of proposal.fontes) {
    const item = element("li");
    item.append(sourceLink(request, proposal, source));
    const proof = proofPages(source.cnpj_evidencia);
    if (proof) item.append(element("span", " · " + proof, "meta"));
    files.append(item);
  }
  sources.append(element("h3", "Cotações de origem"), files);
  body.append(sources);
  return body;
}

function copyProposal(request) {
  const { pedidos, pendencias, totais_pecas, fornecedores_sem_retorno = [] } = request.proposta.relatorio;
  const text = ["Proposta de reposição · " + request.loja, "Referência da proposta: " + request.proposta.id];
  for (const [currency, total] of Object.entries(totais_pecas)) {
    text.push("Subtotal cotado das peças: " + money(total, currency));
  }
  for (const order of pedidos) {
    const supplier = order.fornecedor_cnpj ? order.fornecedor + " · " + formatCnpj(order.fornecedor_cnpj) : order.fornecedor;
    text.push("", supplier + " · " + money(order.subtotal, order.moeda));
    if (order.frete_informado) text.push("Frete informado: " + order.frete_informado);
    for (const item of order.itens) {
      const description = item.codigo_pedido ? `${item.descricao} (cód. ${item.codigo_pedido})` : item.descricao;
      text.push(`${item.quantidade} × ${description} · ${item.apresentacao} · ${money(item.subtotal, order.moeda)}`);
    }
  }
  if (fornecedores_sem_retorno.length) {
    text.push("", "Fornecedores sem retorno no encerramento:", ...fornecedores_sem_retorno.map(
      (supplier) => supplier.fornecedor + " · " + formatCnpj(supplier.fornecedor_cnpj),
    ));
  }
  if (pendencias.length) text.push("", "Itens pendentes, fora da compra:", ...pendencias.map(
    (item) => `${item.quantidade} × ${item.descricao}. ${item.motivo}`,
  ));
  text.push("", "Confirme frete, impostos, pedido mínimo, validade, estoque e prazo. Inclua a referência acima na sua resposta de aprovação.");

  return copyText(text.join("\n"), "Copiar proposta", "Texto da proposta", "Proposta copiada.");
}

function copyText(text, action, label, confirmation) {
  const region = element("div", "", "fields");
  const control = element("button", action, "button secondary");
  control.type = "button";
  const fallback = element("textarea");
  if (typeof text === "string") fallback.value = text;
  fallback.setAttribute("aria-label", label);
  fallback.rows = 7;
  fallback.readOnly = true;
  fallback.hidden = true;
  const message = element("p", "", "meta");
  message.setAttribute("role", "status");
  control.addEventListener("click", async () => {
    if (typeof text === "function") fallback.value = text();
    try {
      await navigator.clipboard.writeText(fallback.value);
      message.textContent = confirmation;
    } catch {
      fallback.hidden = false;
      fallback.focus();
      fallback.select();
      message.textContent = "O texto foi selecionado. Use o comando de copiar do navegador.";
    }
  });
  region.append(control, fallback, message);
  return region;
}

function deadlineWithOffset(value) {
  const offset = -new Date(value).getTimezoneOffset();
  const pad = (number) => String(number).padStart(2, "0");
  const stamp = value.length === 16 ? value + ":00" : value;
  return stamp + (offset >= 0 ? "+" : "-") + pad(Math.trunc(Math.abs(offset) / 60)) + ":" + pad(Math.abs(offset) % 60);
}

function startRound(request) {
  const block = detailsBlock(request.rodadas.length ? "Abrir nova rodada" : "Iniciar rodada de cotação");
  block.open = true;
  const form = element("form", "", "fields");
  form.dataset.draftKey = request.id + ":abrir_rodada";
  const deadline = element("label", "Prazo para receber as cotações", "field");
  const date = element("input");
  date.type = "datetime-local";
  date.name = "prazo";
  date.required = true;
  deadline.append(date);
  const supplierList = element("fieldset", "", "round-suppliers fields");
  form.append(
    deadline, supplierList, supplierRegisterLink(),
    field("Condições adicionais para incluir na solicitação", "condicoes", { area: true, required: false, maxLength: 4000 }),
    field("Registrado por", "autor"),
  );
  submitControls(form, "Abrir rodada e preparar solicitações");
  setupForm(form, "Preparando solicitações…", (data) => {
    const selected = data.getAll("fornecedores_cnpj");
    if (!selected.length || selected.length > 10) throw new Error("Selecione de 1 a 10 fornecedores.");
    return post("/" + request.id + "/rodadas", {
      versao: request.versao,
      autor: data.get("autor"),
      prazo: deadlineWithOffset(data.get("prazo")),
      fornecedores_cnpj: selected,
      condicoes: data.get("condicoes")?.trim() || null,
    });
  });
  block.append(form);
  return block;
}

function roundAction(request, path, title, extraFields, send) {
  const block = detailsBlock(title);
  const form = element("form", "", "fields");
  form.dataset.draftKey = path + ":" + title;
  form.append(field("Registrado por", "autor"), ...extraFields);
  submitControls(form, title);
  setupForm(form, "Registrando…", (data) => send(path, data, request.versao));
  block.append(form);
  return block;
}

function roundUpload(request, path, title, mode) {
  const filesLabel = element("label", "PDFs da cotação do fornecedor", "field");
  const files = element("input");
  files.type = "file";
  files.name = "cotacoes";
  files.accept = ".pdf,application/pdf";
  files.multiple = true;
  files.required = true;
  filesLabel.append(files);
  const fields = [filesLabel];
  if (mode !== "responder") fields.push(field("Motivo da alteração", "motivo", { area: true, maxLength: 4000 }));
  return roundAction(request, path + "/pdfs", title, fields, (url, data, versao) => {
    data.append("versao", versao);
    data.append("modo", mode);
    return api(url, { method: "POST", body: data });
  });
}

function roundNoOffer(request, path, correction = false) {
  const title = correction ? "Corrigir retorno sem oferta" : "Registrar sem oferta";
  const label = correction ? "Motivo da correção e resposta do fornecedor" : "Resposta do fornecedor";
  return roundAction(request, path + "/eventos", title, [field(label, "nota", { area: true, maxLength: 4000 })],
    (url, data, versao) => post(url, {
      versao, autor: data.get("autor"), tipo: correction ? "corrigir_sem_oferta" : "sem_oferta", nota: data.get("nota"),
    }));
}

function roundSupplier(request, round, supplier, open) {
  const suffix = "/" + request.id + "/rodadas/" + round.id;
  const path = suffix + "/fornecedores/" + supplier.cnpj;
  const waiting = supplier.resposta === "aguardando";
  const sent = supplier.enviada_em ? "Envio em " + dateFormat.format(new Date(supplier.enviada_em)) : "Envio sem registro";
  let response = waiting ? "Aguardando" : (supplier.resposta === "com_pdf" ? "PDF recebido e validado" : "Sem oferta");
  if (waiting && round.encerrada_em) response = "Sem retorno no encerramento";
  if (waiting && supplier.prazo_passou) response = "Prazo de resposta passou";
  const block = detailsBlock(supplier.nome + " · " + formatCnpj(supplier.cnpj) + " · " + response);
  block.open = open;
  const body = element("div", "", "proposal-content");
  if (supplier.respondida_em) response += " em " + dateFormat.format(new Date(supplier.respondida_em));
  body.append(element("p", response + " · " + sent, "meta"));
  if (supplier.acompanhar_em) {
    body.append(element("p", "Acompanhar a partir de " + dateFormat.format(new Date(supplier.acompanhar_em)), "meta"));
  }
  if (supplier.nota) body.append(element("p", supplier.nota, "event-note"));
  for (const source of supplier.fontes) {
    const link = element("a", source.arquivo_pdf, "text-button");
    link.href = base + suffix + "/fontes/" + source.id;
    link.download = source.arquivo_pdf;
    const line = element("p", "", "meta");
    const proof = proofPages(source.cnpj_evidencia);
    const state = source.arquivada_em ? " · PDF arquivado" : "";
    line.append(link, document.createTextNode((proof ? " · " + proof : "") + state));
    body.append(line);
  }
  if (waiting && !round.encerrada_em) {
    if (supplier.proximo_passo === "copiar_solicitacao") {
      const invitation = () => Date.now() >= Date.parse(round.prazo) && supplier.rascunho_solicitacao_tardia ?
        supplier.rascunho_solicitacao_tardia : supplier.rascunho_solicitacao;
      body.append(copyText(invitation, "Copiar solicitação", "Texto da solicitação", "Solicitação copiada."));
      body.append(roundAction(request, path + "/eventos", "Registrar envio manual", [], (url, data, versao) =>
        post(url, { versao, autor: data.get("autor"), tipo: "registrar_envio" })));
    }
    if (supplier.rascunho_cobranca) {
      body.append(copyText(supplier.rascunho_cobranca, "Copiar cobrança", "Texto da cobrança", "Cobrança copiada."));
    }
    body.append(roundUpload(request, path, "Registrar cotação em PDF", "responder"), roundNoOffer(request, path));
  } else if (!round.encerrada_em) {
    if (supplier.resposta === "com_pdf") body.append(roundUpload(request, path, "Complementar cotação em PDF", "complementar"));
    body.append(roundUpload(request, path, "Corrigir resposta com PDFs", "corrigir"), roundNoOffer(request, path, true));
  }
  block.append(body);
  return block;
}

function roundCard(request, round, historical = false) {
  const block = historical ? detailsBlock("Rodada de " + dateFormat.format(new Date(round.criada_em))) : card("Rodada do agente");
  const body = element("div", "", "proposal-content");
  const pending = round.fornecedores.filter((supplier) => supplier.resposta === "aguardando");
  const waiting = pending.length;
  body.append(element("p", "Prazo de resposta: " + dateFormat.format(new Date(round.prazo)), "meta"));
  const result = {
    proposta_gerada: "O agente montou a proposta com as cotações recebidas.",
    sem_ofertas: "Rodada encerrada sem cotações. Abra outra rodada para continuar.",
    sem_ofertas_elegiveis: "O agente registrou as pendências. Reabra a cotação para tentar outra rodada.",
  }[round.resultado];
  const progress = result || ((round.fornecedores.length - waiting) + " de " + round.fornecedores.length + " respostas registradas.");
  body.append(element("p", progress + (round.encerrada_em && waiting ? " Sem retorno: " + waiting + "." : ""), "message"));
  if (round.motivo_encerramento) body.append(element("p", "Encerramento antecipado: " + round.motivo_encerramento, "event-note"));
  const next = pending.find((supplier) => supplier.proximo_passo === "copiar_cobranca") || pending[0];
  for (const supplier of round.fornecedores) {
    body.append(roundSupplier(request, round, supplier, Boolean(!round.encerrada_em && supplier === next)));
  }
  if (!round.encerrada_em) {
    body.append(roundAction(request, "/" + request.id + "/rodadas/" + round.id + "/encerrar",
      "Encerrar com respostas faltando", [field("Motivo do encerramento", "motivo", { area: true, maxLength: 4000 })],
      (path, data, versao) => post(path, { versao, autor: data.get("autor"), motivo: data.get("motivo") })));
  }
  block.append(body);
  return block;
}

function quoteForm(request) {
  const block = detailsBlock(request.proposta ? "Gerar nova proposta" : "Preparar proposta");
  block.open = !request.proposta;
  const form = element("form", "", "fields");
  form.dataset.draftKey = request.id + ":proposta_manual";
  const label = element("label", "Cotações recebidas (PDF)", "field");
  const files = element("input");
  files.type = "file";
  files.name = "cotacoes";
  files.accept = ".pdf,application/pdf";
  files.multiple = true;
  files.required = true;
  label.append(element("small", "Até 10 PDFs, somando até 50 MB. O PDF precisa identificar o CNPJ do emissor. Selecione um cadastro com o mesmo CNPJ."), files);
  const supplierFields = element("div", "", "supplier-fields");
  files.addEventListener("change", () => {
    supplierFields.replaceChildren();
    files.setCustomValidity(files.files.length > 10 ? "Selecione até 10 PDFs." : "");
    for (const file of [...files.files].slice(0, 10)) {
      const fieldLabel = element("label", "Fornecedor de " + file.name, "field");
      const select = element("select");
      select.name = "fornecedores_cnpj";
      select.required = true;
      fieldLabel.append(select);
      supplierFields.append(fieldLabel);
    }
    supplierSelects();
  });
  form.append(label, supplierFields, supplierRegisterLink(), field("Preparado por", "autor"));
  submitControls(form, "Conferir peças e salvar proposta");
  setupForm(form, "Lendo cotações e conferindo as peças…", (data) => {
    data.append("versao", request.versao);
    return api("/" + request.id + "/propostas", { method: "POST", body: data });
  });
  block.append(form);
  return block;
}

function actionDraftTarget(request, type) {
  switch (type) {
    case "aprovar_proposta":
    case "reabrir_cotacao":
      return [request.proposta?.id];
    case "invalidar_aprovacao":
    case "confirmar_pedidos":
      return [request.proposta?.id, request.historico.find((event) => event.tipo === "aprovar_proposta")?.id];
    case "registrar_divergencia":
    case "registrar_entrega":
      return [request.historico.find((event) => event.tipo === "confirmar_pedidos")?.id];
    case "resolver_divergencia":
      return [request.divergencia_aberta?.id];
    default:
      return [];
  }
}

function actionForm(request, type, title, noteLabel, noteRequired = true) {
  const block = detailsBlock(title);
  const form = element("form", "", "fields");
  form.dataset.draftKey = [request.id, type, ...actionDraftTarget(request, type)].join(":");
  const approving = type === "aprovar_proposta";
  const reportingDivergence = type === "registrar_divergencia";
  form.append(field("Registrado por", "autor"));
  if (reportingDivergence) form.append(field("Pedidos afetados", "pedidos_afetados", { maxLength: 500 }));
  if (approving) {
    const reference = field("Referência informada pela loja", "proposta_id", { maxLength: 36 });
    reference.querySelector("input").autocomplete = "off";
    form.append(reference, field("Quem aprovou pela loja", "aprovador"),
      field("Condições, valor total e prazo aprovados", "condicoes_aprovadas", { area: true, maxLength: 4000 }));
  }
  form.append(field(noteLabel, "nota", { area: true, required: noteRequired, maxLength: 4000 }));
  if (approving) {
    form.append(checkbox("O comprador aprovou esta proposta após conferência de frete, impostos, pedido mínimo, validade, estoque e prazo.", "condicoes_conferidas"));
    if (request.proposta.relatorio.pendencias.length) {
      form.append(checkbox("A aprovação cobre apenas os itens elegíveis. Os itens pendentes ficam fora da compra.", "ciente_das_pendencias"));
    }
  }
  submitControls(form, title);
  setupForm(form, "Registrando…", (data) => post("/" + request.id + "/eventos", {
    tipo: type,
    versao: request.versao,
    autor: data.get("autor"),
    nota: data.get("nota")?.trim() || null,
    ...(reportingDivergence && { pedidos_afetados: data.get("pedidos_afetados") }),
    ...(approving && {
      proposta_id: data.get("proposta_id").trim(),
      aprovador: data.get("aprovador"),
      condicoes_aprovadas: data.get("condicoes_aprovadas"),
      condicoes_conferidas: data.has("condicoes_conferidas"),
      ciente_das_pendencias: data.has("ciente_das_pendencias"),
    }),
  }));
  block.append(form);
  return block;
}

function historyCard(request) {
  const cardNode = card("Histórico da compra");
  const list = element("ol", "", "event-list");
  for (const event of request.historico) {
    const item = element("li");
    item.append(element("strong", events[event.tipo]),
      element("p", dateFormat.format(new Date(event.criado_em)) + " · " +
        (event.origem === "agente" ? "Automático · " : "") + event.autor, "meta"));
    if (event.nota) item.append(element("p", event.nota, "event-note"));
    if (event.proposta_aprovada_id) {
      item.append(element("p", "Referência da proposta: " + event.proposta_aprovada_id, "meta"));
    }
    if (event.aprovacao) {
      item.append(element("p", "Aprovada pela loja por " + event.aprovacao.aprovador, "event-note"),
        element("p", "Condições aprovadas: " + event.aprovacao.condicoes_aprovadas, "event-note"));
      if (event.aprovacao.ciente_das_pendencias) {
        item.append(element("p", "Aprovação registrada com ciência dos itens pendentes.", "meta"));
      }
    }
    if (event.tipo === "salvar_proposta" && event.id !== request.proposta?.id) {
      const archived = element("details");
      const snapshot = element("div");
      archived.append(element("summary", "Conferir proposta anterior", "text-button"), snapshot);
      let loadState = "";
      archived.addEventListener("toggle", async () => {
        if (!archived.open || loadState) return;
        loadState = "loading";
        snapshot.textContent = "Carregando proposta…";
        try {
          const proposal = await api("/" + request.id + "/propostas/" + event.id);
          snapshot.replaceChildren(proposalBody(request, proposal));
          loadState = "loaded";
        } catch (error) {
          snapshot.textContent = error.message;
          loadState = "";
        }
      });
      item.append(archived);
    }
    list.append(item);
  }
  cardNode.append(list);
  return cardNode;
}

function showRequest(request, updated = false) {
  if (updated) {
    rememberRequest(request);
    history.replaceState(null, "", "?id=" + request.id);
  }
  renderQueue(request.id);
  const title = element("h2", request.loja);
  title.tabIndex = -1;
  const intro = element("div");
  intro.append(title, element("p", "Registrada em " + dateFormat.format(new Date(request.criado_em)), "meta"));
  const heading = element("header", "", "request-header card");
  heading.append(intro, badge(request.status));
  const requestList = detailsBlock("Lista de peças solicitadas");
  const rows = element("pre", request.lista, "request-list fields");
  requestList.append(rows);
  panel.replaceChildren(heading, requestList);
  const [latestRound, ...olderRounds] = request.rodadas;
  if (["recebida", "em_cotacao"].includes(request.status) && (!latestRound || latestRound.encerrada_em)) {
    panel.append(startRound(request));
    roundSupplierOptions();
  }
  if (latestRound) panel.append(roundCard(request, latestRound));
  const orders = request.proposta?.relatorio.pedidos || [];
  const sources = request.proposta?.fontes || [];
  const verifiedSuppliers = request.proposta?.conferencia_atual && orders.length > 0 && sources.length > 0 &&
    sources.every((source) => source.cnpj_evidencia?.rotulo && source.cnpj_evidencia.cnpj === source.fornecedor_cnpj);
  if (request.proposta) {
    const proposal = card("Proposta de compra");
    proposal.id = "proposta-atual";
    proposal.append(proposalBody(request, request.proposta));
    if (verifiedSuppliers) proposal.append(copyProposal(request));
    panel.append(proposal);
  }
  if (request.status === "proposta_pronta" && verifiedSuppliers) {
    panel.append(actionForm(request, "aprovar_proposta", "Registrar aprovação da loja",
      "Origem da aprovação (ex.: e-mail ou mensagem com data)"));
  } else if (orders.length && !verifiedSuppliers && ["proposta_pronta", "aprovada"].includes(request.status)) {
    panel.append(element("p", "Esta proposta é anterior à conferência atual do emissor e do estoque. Reabra a cotação e gere outra proposta.", "message"));
  }
  if (!latestRound && ["em_cotacao", "proposta_pronta"].includes(request.status)) panel.append(quoteForm(request));
  if (request.divergencia_aberta) {
    const warning = element("div", "", "message");
    warning.append(element("strong", "Divergência pendente. Resolva para concluir a entrega."),
      element("p", request.divergencia_aberta.nota, "event-note"));
    panel.append(warning, actionForm(request, "resolver_divergencia", "Registrar resolução", "Descreva a solução e a evidência da correção"));
  }
  for (const action of actions[request.status] || []) {
    if (request.divergencia_aberta && ["registrar_entrega", "registrar_divergencia"].includes(action[0])) continue;
    if (action[0] !== "confirmar_pedidos" || verifiedSuppliers) panel.append(actionForm(request, ...action));
  }
  for (const round of olderRounds) panel.append(roundCard(request, round, true));
  panel.append(historyCard(request));
  const saved = savedDrafts.get(request.id);
  if (saved) panel.append(saved);
  if (updated) title.focus();
}

setupForm(requestForm, "Registrando solicitação…", (data) => post("", {
  id: requestToken,
  loja: data.get("loja"),
  lista: data.get("lista"),
  autor: data.get("autor"),
  nota: data.get("nota")?.trim() || null,
}), () => {
  requestToken = requestId();
  requestForm.reset();
  newRequest.open = false;
});

setupForm(supplierForm, "Salvando fornecedor…", (data) => post("/fornecedores", {
  nome: data.get("nome"),
  cnpj: data.get("cnpj"),
}), () => supplierForm.reset(), (supplier) => {
  if (!suppliers.some((row) => row.cnpj === supplier.cnpj)) {
    suppliers = [...suppliers, supplier].sort((left, right) => left.nome.localeCompare(right.nome, "pt-BR"));
  }
  supplierSelects();
  roundSupplierOptions();
  showMessage(supplierForm.querySelector("[role=status]"), supplier.nome + " está disponível para seleção.");
});

try {
  [requests, suppliers] = await Promise.all([api(""), api("/fornecedores")]);
  renderQueue();
  const selected = new URL(location.href).searchParams.get("id");
  if (selected) showRequest(await api("/" + encodeURIComponent(selected)));
  if (!requests.length) newRequest.open = true;
} catch (error) {
  queue.replaceChildren(element("p", "Não foi possível carregar as solicitações.", "empty"));
  showMessage(status, error.message, true);
} finally {
  queue.removeAttribute("aria-busy");
}
