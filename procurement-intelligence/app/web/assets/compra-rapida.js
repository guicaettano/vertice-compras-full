const form = document.querySelector("#purchase-form");
const requestPdf = document.querySelector("#request-pdf");
const requestText = document.querySelector("#request-text");
const quoteFiles = document.querySelector("#quote-files");
const supplierFields = document.querySelector("#supplier-fields");
const status = document.querySelector("#purchase-status");
const report = document.querySelector("#report");
const reportBody = document.querySelector("#report-body");
const submitButton = form.querySelector("button[type=submit]");

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function showStatus(text, error = false) {
  status.textContent = text;
  status.classList.toggle("error", error);
  status.hidden = !text;
}

function updateRequestFields() {
  requestText.disabled = requestPdf.files.length > 0;
  requestPdf.disabled = requestText.value.trim().length > 0 && !requestPdf.files.length;
}

function updateSuppliers() {
  supplierFields.replaceChildren();
  for (const file of quoteFiles.files) {
    const label = element("label", "", "field");
    const input = element("input");
    input.type = "text";
    input.name = "fornecedores";
    input.required = true;
    input.maxLength = 150;
    label.append(element("span", "Fornecedor"), element("small", file.name), input);
    supplierFields.append(label);
  }
}

function card(title, caption = "") {
  const block = element("section", "", "card");
  const head = element("header", "", "card-head");
  const labels = element("div");
  labels.append(element("h2", title));
  if (caption) labels.append(element("p", caption));
  head.append(labels);
  block.append(head);
  return block;
}

function notes(title, texts) {
  const block = card(title);
  const list = element("ul");
  for (const text of texts) list.append(element("li", text));
  const wrapper = element("div", "", "fields");
  wrapper.append(list);
  block.append(wrapper);
  return block;
}

function money(value, currency) {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat("pt-BR", { style: "currency", currency }).format(Number(value));
}

function supplierOrder(order) {
  const block = card(order.fornecedor, order.arquivo_pdf);
  const scroll = element("div", "", "table-scroll supplier-table");
  const table = element("table");
  const headers = table.createTHead().insertRow();
  for (const title of ["Qtd.", "Descrição e código", "Subtotal", "Justificativa e fonte"]) {
    const heading = element("th", title);
    heading.scope = "col";
    headers.append(heading);
  }
  const rows = table.createTBody();
  for (const item of order.itens) {
    const row = rows.insertRow();
    row.insertCell().textContent = item.quantidade;
    const part = row.insertCell();
    part.append(element("strong", item.descricao));
    if (item.codigo_pedido) part.append(element("span", "Código " + item.codigo_pedido, "cell-note"));
    if (item.descricao_pedido && item.descricao_pedido !== item.descricao) {
      part.append(element("span", "Pedido: " + item.descricao_pedido, "cell-note"));
    }
    const subtotal = row.insertCell();
    subtotal.textContent = money(item.subtotal, order.moeda);
    if (item.preco_unitario !== null && item.preco_unitario !== undefined) {
      subtotal.append(element("span", money(item.preco_unitario, order.moeda) + " por unidade ofertada", "cell-note"));
    }
    const reason = row.insertCell();
    const list = element("ul");
    for (const text of item.justificativas) list.append(element("li", text));
    reason.append(list);
    if (item.pagina) {
      const line = item.linha ? ", linha " + item.linha : "";
      reason.append(element("span", "Página " + item.pagina + line + " da cotação", "cell-note"));
    }
  }
  scroll.append(table);
  block.append(scroll, element("p", "Subtotal das peças: " + money(order.subtotal, order.moeda), "context-note"));
  if (order.frete_informado) {
    block.append(element("p", "Frete na cotação: " + order.frete_informado, "context-note"));
  }
  return block;
}

function renderReport(data) {
  reportBody.replaceChildren();
  for (const order of data.pedidos) reportBody.append(supplierOrder(order));
  if (!data.pedidos.length) {
    reportBody.append(element("p", "Nenhuma compra recomendada com as cotações recebidas.", "empty card"));
  }
  if (data.pendencias.length) {
    reportBody.append(notes("Pendências", data.pendencias.map(
      (item) => item.quantidade + " × " + item.descricao + " — " + item.motivo,
    )));
  }
  if (data.avisos.length) reportBody.append(notes("Avisos", data.avisos));
  if (data.ia?.analise) {
    reportBody.append(notes("Análise da IA", Array.isArray(data.ia.analise) ? data.ia.analise : [data.ia.analise]));
  }
  if (data.ia?.status === "desativada") {
    reportBody.append(element("p", "IA local não configurada. O relatório usa as evidências do motor de correspondência.", "context-note"));
  }
  if (data.ia?.status === "indisponivel") {
    reportBody.append(element("p", "IA local indisponível durante esta análise. As evidências do motor estão no relatório.", "context-note"));
  }
  report.hidden = false;
  document.querySelector("#report-title").focus();
}

requestPdf.addEventListener("change", updateRequestFields);
requestText.addEventListener("input", updateRequestFields);
quoteFiles.addEventListener("change", updateSuppliers);
document.querySelector("#print-report").addEventListener("click", () => window.print());

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  report.hidden = true;
  if (!requestPdf.files.length && !requestText.value.trim()) {
    showStatus("Anexe o PDF do pedido ou cole a lista de peças.", true);
    requestText.focus();
    return;
  }
  if (quoteFiles.files.length > 10) {
    showStatus("Selecione até 10 cotações por relatório.", true);
    quoteFiles.focus();
    return;
  }

  const data = new FormData(form);
  if (!requestPdf.files.length) data.delete("pedido_pdf");
  if (!requestText.value.trim() || requestText.disabled) data.delete("pedido");
  const suppliers = data.getAll("fornecedores").map((name) => name.trim());
  if (suppliers.some((name) => !name)) {
    showStatus("Preencha o fornecedor de cada cotação.", true);
    return;
  }
  data.delete("fornecedores");
  for (const supplier of suppliers) data.append("fornecedores", supplier);

  submitButton.disabled = true;
  form.setAttribute("aria-busy", "true");
  showStatus("Lendo as cotações e conferindo as peças…");
  try {
    const response = await fetch("/api/compra-rapida", { method: "POST", body: data });
    const result = await response.json().catch(() => null);
    if (!response.ok || !result) {
      const detail = result?.detail;
      throw new Error(typeof detail === "string" ? detail : "A análise falhou. Confira os arquivos e tente novamente.");
    }
    showStatus("");
    renderReport(result);
  } catch (error) {
    showStatus(error.message || "Não foi possível gerar o relatório.", true);
  } finally {
    submitButton.disabled = false;
    form.removeAttribute("aria-busy");
  }
});

updateRequestFields();
updateSuppliers();
