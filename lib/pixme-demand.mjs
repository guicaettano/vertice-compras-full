import { explainPixmeItem, prioritizePixmeItems } from "./pixme-explanations.mjs";

const stores = ["rr-motos", "rr-autopecas"];
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
const noStore = { "Cache-Control": "private, no-store" };
const reply = (status, detail) => Response.json({detail}, {status, headers:noStore});

function origin(value) {
  const url = new URL(value);
  if (url.protocol !== "https:" || url.origin !== value) throw new Error("Origem HTTPS inválida.");
  return url.origin;
}

async function jsonPayload(request, limit = 8192) {
  let size = 0;
  let text = "";
  const decoder = new TextDecoder("utf-8",{fatal:true});
  for await (const chunk of request.body) {
    size += chunk.byteLength;
    if (size > limit) return null;
    text += decoder.decode(chunk,{stream:true});
  }
  return JSON.parse(text+decoder.decode());
}

async function comparisonPayload(request) {
  const type = request.headers.get("content-type") ?? "";
  if (!/^multipart\/form-data;\s*boundary=(?:[A-Za-z0-9._-]{1,70}|"[A-Za-z0-9._-]{1,70}")$/i.test(type)) {
    return reply(415, "Envie as cotações em um formulário multipart.");
  }
  // Teto do Pixme para o formulário completo, inclusive sem Content-Length.
  const maxBytes = 4 * 1024 * 1024;
  const tooLarge = () => reply(413, "A comparação online aceita até 4 MiB no total, incluindo os dados do formulário. Reduza os arquivos.");
  const length = request.headers.get("content-length");
  if (!request.body || (length !== null && !/^\d+$/.test(length))) return reply(400, "Envio inválido.");
  if (Number(length) > maxBytes) return tooLarge();
  const chunks = [];
  let size = 0;
  for await (const chunk of request.body) {
    size += chunk.byteLength;
    if (size > maxBytes) return tooLarge();
    chunks.push(chunk);
  }
  if (!size || (length !== null && Number(length) !== size)) return reply(400, "Envio incompleto.");
  return new Blob(chunks);
}

export async function proxyPixmeDemand(request, parts) {
  const path = parts.join("/");
  const analysis = request.method === "POST" && path === "ciclos/analisar";
  const comparison = request.method === "POST" && path === "cotacoes/comparar";
  const explanation = request.method === "POST" && path === "explicacoes";
  const prioritization = request.method === "POST" && path === "prioridades";
  const polling = request.method === "GET" && /^ciclos\/analises\/(?:[a-f0-9]{32}|atual)$/.test(path);
  const discovery = request.method === "GET" && path === "pixme/lojas";
  if (!analysis && !comparison && !explanation && !prioritization && !polling && !discovery && !(request.method === "GET" && ["vendas", "estoque", "configuracoes"].includes(path))) {
    return reply(404, "Operação indisponível.");
  }
  const authorization = request.headers.get("authorization");
  if (!/^Bearer [A-Za-z0-9._~-]{1,8192}$/.test(authorization ?? "")) {
    return reply(401, "Entre no Pixme para consultar o Vértice.");
  }
  const query = new URL(request.url).searchParams;
  let payload;
  let key;
  if (analysis) {
    key = request.headers.get("idempotency-key");
    if (request.headers.get("content-type") !== "application/json" || !/^[\w-]{8,128}$/.test(key ?? "")) {
      return reply(400, "Envio de análise inválido.");
    }
    try {
      payload = await jsonPayload(request);
      if (!payload || Array.isArray(payload) || payload.modo !== "erp_automatico") throw new Error();
    } catch {
      return reply(400, "Análise ERP inválida.");
    }
  }
  const store = analysis ? payload.loja_id : query.get("loja_id");
  if ((comparison || explanation || prioritization) && query.getAll("loja_id").length !== 1) return reply(400, "Selecione uma única loja.");
  if (!discovery && !stores.includes(store)) return reply(400, "Selecione uma loja válida.");

  try {
    const supabase = origin(process.env.PIXME_SUPABASE_URL);
    const apikey = process.env.PIXME_SUPABASE_PUBLIC_KEY;
    const mapping = JSON.parse(process.env.PIXME_PROCUREMENT_STORES ?? "{}");
    if (!apikey || !mapping || typeof mapping !== "object" || Array.isArray(mapping) ||
      Object.entries(mapping).some(([id, value]) => !stores.includes(id) ||
        typeof value?.pixmeStoreId !== "string" || !uuid.test(value.pixmeStoreId) ||
        typeof value?.ownerId !== "string" || !uuid.test(value.ownerId)) ||
      new Set(Object.values(mapping).map(value=>value.pixmeStoreId.toLowerCase())).size !== Object.keys(mapping).length) {
      return reply(503, "Integração de lojas indisponível.");
    }
    const headers = {apikey, authorization};
    const identityOptions = {headers, redirect:"error", cache:"no-store", signal:AbortSignal.timeout(8000)};
    const identity = await fetch(supabase+"/auth/v1/user", identityOptions);
    if ([401, 403].includes(identity.status)) return reply(401, "Sessão do Pixme inválida ou expirada.");
    if (!identity.ok) return reply(503, "A autenticação do Pixme está indisponível.");
    const user = await identity.json();
    if (typeof user.id !== "string" || !uuid.test(user.id)) return reply(401, "Sessão do Pixme inválida.");
    const candidates = (discovery ? stores : [store]).filter(id=>
      mapping[id]?.ownerId.toLowerCase() === user.id.toLowerCase());
    if (!candidates.length) return reply(403, "Seu usuário não tem acesso a esta loja.");
    const filter = new URLSearchParams({select:"id", owner_id:"eq."+user.id,
      id:"in.("+candidates.map(id=>mapping[id].pixmeStoreId).join(",")+")"});
    const owned = await fetch(supabase+"/rest/v1/stores?"+filter, identityOptions);
    if (!owned.ok) return reply(503, "O cadastro de lojas do Pixme está indisponível.");
    const ids = new Set((await owned.json()).map(row=>row.id.toLowerCase()));
    const authorized = candidates.filter(id=>ids.has(mapping[id].pixmeStoreId.toLowerCase()));
    if (!authorized.length) return reply(403, "Seu usuário não tem acesso a esta loja.");
    if (discovery) return Response.json({lojas:authorized}, {headers:noStore});
    if (explanation || prioritization) {
      if (request.headers.get("content-type") !== "application/json") return reply(415, "Envie os dados em JSON.");
      try {
        payload = await jsonPayload(request, prioritization ? 16384 : 8192);
      } catch {
        return reply(400, "Dados inválidos.");
      }
      const processItems = prioritization ? prioritizePixmeItems : explainPixmeItem;
      return processItems(payload, user.id.toLowerCase(), request.signal);
    }

    const token = process.env.PROCUREMENT_DEMAND_SERVICE_TOKEN;
    if (!token || !process.env.PROCUREMENT_API_URL) return reply(503, "A API do Vértice está indisponível.");
    const api = origin(process.env.PROCUREMENT_API_URL);
    const actor = "Pixme "+user.id;
    const upstreamHeaders = {authorization:"Bearer "+token, "x-procurement-store":store, "x-procurement-actor":actor};
    const safeQuery = new URLSearchParams();
    if (!analysis) {
      safeQuery.set("loja_id",store);
      for (const name of path === "vendas" ? ["mes","pagina","visao"] : path === "estoque" || polling ? ["pagina"] : []) {
        if (query.has(name)) safeQuery.set(name,query.get(name));
      }
    }
    let body;
    if (comparison) {
      body = await comparisonPayload(request);
      if (body instanceof Response) return body;
      upstreamHeaders["content-type"] = request.headers.get("content-type");
    } else if (analysis) {
      upstreamHeaders["content-type"] = "application/json";
      upstreamHeaders["idempotency-key"] = key;
      payload = {loja_id:store, modo:"erp_automatico", autor:actor,
        janela_dias:payload.janela_dias, cobertura_dias:payload.cobertura_dias, seguranca_dias:payload.seguranca_dias};
      body = JSON.stringify(payload);
    }
    const upstream = await fetch(api+"/api/compras/v1/"+path+(analysis ? "" : "?"+safeQuery), {
      method:request.method, headers:upstreamHeaders, body,
      redirect:"error", cache:"no-store", signal:AbortSignal.timeout(40000),
    });
    if ([401,403].includes(upstream.status)) {
      void upstream.body?.cancel().catch(()=>{});
      return reply(upstream.status, "A API do Vértice recusou a operação.");
    }
    return Response.json(await upstream.json(), {status:upstream.status, headers:noStore});
  } catch (error) {
    if (error.name === "TimeoutError") return reply(504, "A consulta demorou. Tente novamente.");
    return reply(502, "Não foi possível acessar a integração do Vértice.");
  }
}
