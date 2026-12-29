import { dailyConsumption, unitPending } from "./pixme-priorities.mjs";

const pageSize = 250;
export const visiblePageSize = 50;
const responseSignals = new WeakMap();

export function revokeAccess(refs, store, discoveryDenied=false) {
  refs.discovery.current?.abort();
  refs.discovery.current = null;
  if (!store) {
    refs.sessionScope.current?.abort();
    if (discoveryDenied && refs.accessToken.current) {
      refs.sessionScope.current = new AbortController();
    } else {
      refs.accessToken.current = null;
      refs.sessionScope.current = null;
      refs.creation.current.clear();
    }
  } else {
    refs.creation.current.delete(store);
  }
  if (store && refs.operation.current?.store !== store) return false;
  refs.operation.current?.controller.abort();
  refs.operation.current = null;
  return true;
}

export function pendingSubmission(creation, store, body, makeKey=()=>crypto.randomUUID()) {
  const current = creation.current.get(store);
  if (current?.body === body) return current;
  const attempt = {body,key:makeKey()};
  creation.current.set(store,attempt);
  return attempt;
}

export function finishSubmission(creation, job, store) {
  const attempt = creation.current.get(store);
  if (attempt?.jobId && attempt.jobId === job.id && ["concluida","falhou"].includes(job.status)) {
    creation.current.delete(store);
  }
}

export async function demandFetch(url, options, timeoutMs=50000, send=fetch) {
  const deadline = AbortSignal.timeout(timeoutMs);
  const signal = AbortSignal.any([options.signal,deadline]);
  try {
    const response = await send(url,{...options,signal});
    signal.throwIfAborted();
    responseSignals.set(response,signal);
    return response;
  } catch (error) {
    if (deadline.aborted && !options.signal.aborted) {
      throw new Error("A consulta demorou demais. Tente novamente.");
    }
    throw error;
  }
}

export async function demandResponse(response) {
  let data;
  const signal = responseSignals.get(response);
  try {
    data = await response.json();
  } catch (error) {
    signal?.throwIfAborted();
    if (["AbortError","TimeoutError"].includes(error?.name)) throw error;
    throw new Error("O servidor não retornou uma resposta válida. Tente novamente.");
  }
  signal?.throwIfAborted();
  if (!response.ok) throw Object.assign(new Error(
    typeof data?.detail === "string" ? data.detail : "Não foi possível concluir a operação."),
    {status:response.status, ...(response.status === 429 && typeof data?.resumo === "string"
      ? {resumo:data.resumo.trim()} : {})});
  return data;
}

function waitForPoll(signal, delay) {
  signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", cancel);
      resolve();
    }, delay);
    function cancel() {
      clearTimeout(timer);
      reject(signal.reason);
    }
    signal.addEventListener("abort",cancel,{once:true});
  });
}

export async function pollDemand(id, read, signal, retries=120, delay=2500) {
  const deadline = AbortSignal.timeout(5 * 60 * 1000);
  const combined = AbortSignal.any([signal,deadline]);
  const message = "A análise ainda está em andamento. Use Consultar última análise para acompanhar.";
  try {
    for (let attempt=0; attempt<=retries; attempt++) {
      combined.throwIfAborted();
      const job = await read(combined);
      combined.throwIfAborted();
      if (job.id !== id) throw new Error("Análise de outra solicitação.");
      if (!["pendente","executando"].includes(job.status)) return job;
      if (attempt < retries) await waitForPoll(combined,delay);
    }
  } catch (error) {
    if (!deadline.aborted || signal.aborted) throw error;
  }
  throw new Error(message);
}

export function visibleDemandPage(lines, requested) {
  const total = Math.ceil(lines.length / visiblePageSize);
  const page = Math.max(1,Math.min(requested,total));
  const offset = (page - 1) * visiblePageSize;
  return {total,page,visible:lines.slice(offset,offset+visiblePageSize)};
}

export function demandPage(job, page, number) {
  const rows = page.resultado?.linhas;
  const expected = Math.min(pageSize, job.total_linhas - (number - 1) * pageSize);
  const summary = page.resultado?.resumo;
  if (page.status !== "concluida" || page.id !== job.id || page.pagina !== number ||
      page.resultado?.loja_id !== job.resultado.loja_id ||
      page.total_paginas !== job.total_paginas || page.total_linhas !== job.total_linhas ||
      !Number.isSafeInteger(job.total_linhas) || job.total_linhas < 0 ||
      job.total_paginas !== Math.max(1, Math.ceil(job.total_linhas / pageSize)) ||
      !Number.isSafeInteger(number) || number < 1 || number > job.total_paginas ||
      (summary && summary.produtos_analisados !== job.total_linhas) ||
      !Array.isArray(rows) || rows.length !== expected) {
    throw new Error("A página recebida não corresponde à análise. Tente novamente.");
  }
  return rows;
}

// A API só oferece páginas por posição. Cada leitura mantém o mesmo ID e a mesma loja.
export async function loadDemandPages(job, cached, fetchPage, signal, onPage) {
  const pages = cached.slice();
  let next = 1;
  const pending = new AbortController();
  const combined = AbortSignal.any([signal, pending.signal]);
  async function worker() {
    while (next <= job.total_paginas) {
      combined.throwIfAborted();
      const number = next++;
      if (pages[number - 1]) continue;
      const page = await fetchPage(number, combined);
      combined.throwIfAborted();
      pages[number - 1] = demandPage(job, page, number);
      onPage(pages.slice());
    }
  }
  try {
    await Promise.all([worker(), worker()]);
  } finally {
    pending.abort();
  }
}

export function demandRows(pages, scope, query) {
  const term = query.trim().toLocaleLowerCase("pt-BR");
  return pages.flat().filter(line =>
    (scope === "todos" || (scope === "compra" ? line.quantidade > 0 : line.situacao === "dados_insuficientes")) &&
    [line.sku, line.descricao, line.marca, line.categoria].some(value =>
      value?.toLocaleLowerCase("pt-BR").includes(term))
  ).sort((a, b) =>
    dailyConsumption(b) - dailyConsumption(a) ||
    a.prioridade - b.prioridade || a.descricao.localeCompare(b.descricao, "pt-BR"));
}

export function demandValues(line) {
  const insufficient = line.situacao === "dados_insuficientes";
  return {
    unit: unitPending(line) ? "A confirmar" : line.unidade,
    target: insufficient ? "—" : line.alvo,
    quantity: insufficient ? "—" : line.quantidade,
  };
}
