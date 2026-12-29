import http from "node:http";
import { json as readJson } from "node:stream/consumers";

// Next inserts x-forwarded-* on direct connections, even on loopback.
// Only accept the exact local values and never relay client headers to FastAPI.
const api = "http://127.0.0.1:8000/api";
const id = "[a-f0-9]{32}";
const allowed = {
  GET: new RegExp(
    "^(?:lojas|configuracoes|ciclos(?:/"+id+"(?:/historico|/arquivos/(?:cotacao|modelo|interna|pedido)|/fontes/"+id+")?)?|propostas/"+id+"/arquivos/(?:[0-9]{14}|interno|faltas|auditoria|todos)|" +
    "agentes(?:/(?:coordenador|estoque|cotacao|comprador))?|" +
    "agentes/execucoes(?:/"+id+"(?:/eventos)?)?|execucoes/"+id+"/eventos|" +
    "politicas|decisoes|visao-geral|memoria/(?:produtos|fornecedores|compras))$"
  ),
  POST: new RegExp(
    "^(?:cotacoes/comparar|ciclos|ciclos/(?:analisar|importar)|ciclos/"+id+"/(?:linhas(?:/ajustar)?|revisar|congelar|rodadas|cenarios|propostas|selecionar|fontes/"+id+"/reprocessar)|rodadas/"+id+
    "/(?:tabelas|pdfs)|decisoes/"+id+"/resolver|politicas/(?:simular|avaliar)|politicas/"+id+"/publicar|" +
    "agentes/(?:coordenador|estoque|cotacao|comprador)/executar|assistente|" +
    "agentes/execucoes/"+id+"/(?:cancelar|retomar)|execucoes/"+id+"/(?:cancelar|retomar))$"
  ),
};
const event = new RegExp("^reposicoes/"+id+"/eventos$");
const line = new RegExp("^ciclos/"+id+"/linhas$");
const failure = (status, detail) => Response.json({ detail }, { status });

async function requestAnalysis(url, headers, body, signal) {
  const payload = Buffer.from(await body.arrayBuffer());
  return new Promise((resolve, reject) => {
    const upstream = http.request(url, {
      method: "POST", signal,
      headers: {...Object.fromEntries(headers), "content-length": payload.length},
    }, response => {
      const status = response.statusCode || 502;
      if (status >= 300 && status < 400) {
        response.resume();
        reject(new Error("Redirecionamento inesperado da API local."));
        return;
      }
      resolve({status, json: () => readJson(response)});
    });
    upstream.once("error", reject);
    upstream.end(payload);
  });
}

export function isLocalPurchaseRequest(request) {
  const headers = request.headers;
  const host = headers.get("host");
  if (!/^(127\.0\.0\.1|localhost):\d+$/.test(host)) return false;
  if (!["same-origin", "none", null].includes(headers.get("sec-fetch-site"))) return false;
  if ((headers.has("origin") || request.method !== "GET") && headers.get("origin") !== "http://"+host) return false;
  for (const [name, value] of headers) {
    if (name === "x-forwarded-host" && value === host) continue;
    if (name === "x-forwarded-port" && value === host.split(":")[1]) continue;
    if (name === "x-forwarded-proto" && value === "http") continue;
    if (name === "x-forwarded-for" && ["127.0.0.1", "::1", "::ffff:127.0.0.1"].includes(value)) continue;
    if (name.startsWith("x-forwarded-") || [
      "via", "x-client-ip", "forwarded", "x-real-ip", "x-original-host", "cf-connecting-ip", "true-client-ip",
    ].includes(name)) return false;
  }
  return true;
}

function target(method, parts, requestUrl) {
  const path = parts.join("/");
  if (method === "GET" && (path === "vendas" || path === "estoque")) {
    const query = new URL(requestUrl).searchParams;
    const loja = query.get("loja_id");
    const mes = query.get("mes");
    const pagina = query.get("pagina") ?? "1";
    const visao = query.get("visao");
    if (!["rr-motos", "rr-autopecas"].includes(loja) || !/^(?:[1-9]\d{0,2}|1000)$/.test(pagina)) return null;
    if (path === "vendas" && !/^\d{4}-(0[1-9]|1[0-2])$/.test(mes)) return null;
    const params = path === "vendas" ? {loja_id:loja, mes, pagina} : {loja_id:loja, pagina};
    if (path === "vendas" && visao !== null) {
      if (!["itens", "vendas"].includes(visao)) return null;
      params.visao = visao;
    }
    return api+"/compras/v1/"+path+"?"+new URLSearchParams(params);
  }
  if (method==="GET" && path==="execucoes") {
    const store = new URL(requestUrl).searchParams.get("loja");
    return ["rr-motos","rr-autopecas"].includes(store) ? api+"/compras/v1/execucoes?loja="+store : null;
  }
  if (method==="GET" && path==="ciclos/lista-ativa") {
    const store = new URL(requestUrl).searchParams.get("loja_id");
    return ["rr-motos","rr-autopecas"].includes(store) ? api+"/compras/v1/"+path+"?loja_id="+store : null;
  }
  if (parts.some(p => !p || /[\\/\x00-\x1f]/.test(p) || p === "." || p === "..")) return null;
  if ((["GET","POST"].includes(method) && path === "reposicoes/fornecedores") ||
      (method === "POST" && event.test(path))) return api+"/"+path;
  if (method === "PATCH" && parts.length === 4 && line.test(parts.slice(0,3).join("/"))) {
    return api+"/compras/v1/"+parts.slice(0,3).join("/")+"/"+encodeURIComponent(parts[3]);
  }
  if (allowed[method]?.test(path)) {
    if (method === "GET") {
      const search = new URL(requestUrl).searchParams;
      const safe = new URLSearchParams();
      const store = search.get("loja_id");
      if (store && ["rr-motos", "rr-autopecas"].includes(store)) safe.set("loja_id", store);
      const state = search.get("estado");
      if (state && ["aberta", "recusada"].includes(state)) safe.set("estado", state);
      const qs = safe.toString();
      return api+"/compras/v1/"+path+(qs ? "?"+qs : "");
    }
    return api+"/compras/v1/"+path;
  }
  return null;
}

export async function proxyPurchase(request, parts) {
  if (process.env.PROCUREMENT_NETLIFY_BUILD === "true" || process.env.NETLIFY === "true") {
    return failure(503, "A API do Vértice para acesso direto ainda não está configurada. Use o Vértice local.");
  }
  if (!isLocalPurchaseRequest(request)) return failure(403, "Use a página local de compras.");
  const { method } = request;
  const url = target(method, parts, request.url);
  if (!url) return failure(404, "Operação indisponível.");
  const headers = new Headers();
  const analysis = method === "POST" && parts.length === 2 && parts[0] === "ciclos" && parts[1] === "analisar";
  const timeout = AbortSignal.timeout(analysis ? 900000 : 120000);
  let body;
  try {
    if (method !== "GET") {
      const upload = parts[0] === "rodadas" || ["ciclos/importar","cotacoes/comparar"].includes(parts.join("/"));
      const type = request.headers.get("content-type") || "";
      if (upload ? !/^multipart\/form-data;\s*boundary=/i.test(type) : type !== "application/json") {
        return failure(415, "Formato de envio inválido.");
      }
      const size = Number(request.headers.get("content-length"));
      if (!request.body || !Number.isSafeInteger(size) || size <= 0) return failure(411, "Informe o tamanho do envio.");
      if (size > (upload ? 21 : 5)*1024*1024) return failure(413, "Envio muito grande.");
      const chunks = [];
      let remaining = size;
      for await (const chunk of request.body) {
        remaining -= chunk.byteLength;
        if (remaining < 0) return failure(413, "Tamanho excedido.");
        chunks.push(chunk);
      }
      if (remaining) return failure(400, "Envio incompleto.");
      body = new Blob(chunks, { type });
      headers.set("content-type", type);
      if (parts[0] === "ciclos" && (parts.length === 1 || ["analisar", "importar"].includes(parts[1]))) {
        const key = request.headers.get("idempotency-key");
        if (!/^[\w-]{8,128}$/.test(key ?? "")) return failure(400, "Identificador da operação inválido.");
        headers.set("idempotency-key", key);
      }
      if (parts.at(-1) === "eventos") {
        const action = JSON.parse(await body.text()).tipo;
        if (!["aprovar_proposta","invalidar_aprovacao"].includes(action)) return failure(403, "Evento indisponível.");
      }
    }
    const result = analysis ? await requestAnalysis(url, headers, body, timeout) : await fetch(url, {
      method, headers, body, cache:"no-store", redirect:"error", signal:timeout,
    });
    const output = new Headers({ "Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff" });
    if (result.ok && method === "GET" && ["arquivos","fontes"].includes(parts[2])) {
      output.set("content-type", result.headers.get("content-type") || "application/octet-stream");
      const disposition = result.headers.get("content-disposition");
      output.set("content-disposition", disposition?.startsWith("attachment") ? disposition : "attachment");
      return new Response(result.body, { status:result.status, headers:output });
    }
    return Response.json(await result.json(), { status:result.status, headers:output });
  } catch {
    if (analysis && timeout.aborted) return failure(504, "O ERP demorou para responder. Tente novamente ou selecione um período de vendas menor.");
    return failure(502, "Conexão interrompida. Confira a API local e atualize a compra antes de repetir a ação.");
  }
}
