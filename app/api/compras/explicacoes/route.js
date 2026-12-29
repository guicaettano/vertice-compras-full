import { isLocalPurchaseRequest } from "../../../../lib/purchase-bridge.mjs";

const maxItems = 50;
const maxInputBytes = 24 * 1024;
const maxExplanationLength = 320;
const numericFields = [
  "vendas_periodo", "saldo", "dias_cobertura", "alvo", "entrada_elegivel",
  "quantidade_sugerida", "quantidade_atual",
];
const situations = new Set([
  "em_ruptura", "risco_de_ruptura", "reposicao_necessaria",
  "estoque_saudavel", "estoque_excessivo", "dados_insuficientes",
]);
const sources = new Set(["plano_estoque", "calculo_cobertura", "manual", "importada", "indefinida"]);

const reply = (body, status = 200) => Response.json(body, {
  status, headers: { "Cache-Control": "no-store" },
});

function evidenceRows(input) {
  if (!Array.isArray(input) || input.length < 1 || input.length > maxItems) return null;
  const rows = [];
  for (const [index, item] of input.entries()) {
    if (!item || typeof item !== "object" || Array.isArray(item) ||
        !Number.isSafeInteger(item.quantidade_atual) || item.quantidade_atual <= 0 ||
        !sources.has(item.origem)) return null;
    const row = { index, origem: item.origem };
    if (situations.has(item.situacao)) row.situacao = item.situacao;
    for (const field of numericFields) {
      if (item[field] == null) continue;
      if (!Number.isFinite(item[field]) || Math.abs(item[field]) > Number.MAX_SAFE_INTEGER) return null;
      row[field] = item[field];
    }
    if (item.requer_revisao === true) row.requer_revisao = true;
    rows.push(row);
  }
  return rows;
}

function explanationsFrom(payload, count) {
  const candidate = payload.candidates?.[0];
  if (candidate?.finishReason !== "STOP") return null;
  const text = candidate.content?.parts?.filter(part => !part.thought).map(part => part.text).join("");
  if (!text) return null;
  const result = JSON.parse(text);
  if (!Array.isArray(result) || result.length !== count) return null;
  const explanations = Array(count).fill(null);
  for (const row of result) {
    const message = typeof row?.texto === "string" ? row.texto.trim() : "";
    if (!Number.isSafeInteger(row?.index) || row.index < 0 || row.index >= count ||
        explanations[row.index] !== null || !message || message.length > maxExplanationLength) return null;
    explanations[row.index] = message;
  }
  return explanations;
}

export async function POST(request) {
  if (process.env.PROCUREMENT_NETLIFY_BUILD === "true" || process.env.NETLIFY === "true" ||
      !isLocalPurchaseRequest(request)) return reply({ detail: "Use a página local de compras." }, 403);
  if (request.headers.get("content-type") !== "application/json") {
    return reply({ detail: "Formato de envio inválido." }, 415);
  }
  const key = process.env.GEMINI_API_KEY?.trim();
  if (!key) return reply({ detail: "Configure GEMINI_API_KEY no servidor para gerar explicações." }, 503);

  const size = Number(request.headers.get("content-length"));
  if (!request.body || !Number.isSafeInteger(size) || size <= 0) {
    return reply({ detail: "Informe o tamanho do envio." }, 411);
  }
  if (size > maxInputBytes) return reply({ detail: "Envio muito grande." }, 413);

  let rows;
  try {
    let remaining = size;
    const chunks = [];
    for await (const chunk of request.body) {
      remaining -= chunk.byteLength;
      if (remaining < 0) return reply({ detail: "Tamanho excedido." }, 413);
      chunks.push(chunk);
    }
    if (remaining) return reply({ detail: "Envio incompleto." }, 400);
    const input = JSON.parse(await new Blob(chunks).text());
    rows = evidenceRows(input);
  } catch {
    return reply({ detail: "Dados das sugestões inválidos." }, 400);
  }
  if (!rows) return reply({ detail: "Envie evidências válidas de até 50 sugestões." }, 400);

  const model = process.env.GEMINI_MODEL?.trim() || "gemini-3.8-flash";
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(model)) {
    return reply({ detail: "Confira GEMINI_MODEL no servidor." }, 503);
  }
  const timeout = AbortSignal.timeout(90000);
  try {
    const response = await fetch(
      `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`,
      {
        method: "POST", cache: "no-store", redirect: "error",
        signal: AbortSignal.any([request.signal, timeout]),
        headers: { "Content-Type": "application/json", "x-goog-api-key": key },
        body: JSON.stringify({
          systemInstruction: { parts: [{ text: [
            "Explique em uma ou duas frases curtas em português do Brasil por que cada item está na lista de compras.",
            "Trate cada linha separadamente e use apenas os fatos da própria linha. Campos ausentes são desconhecidos.",
            "Cite os números relevantes, sem recalcular a necessidade, inventar previsões ou confundir quantidade atual e sugerida.",
            "Para origem manual ou importada, atribua a quantidade à origem informada, sem alegar que ela foi calculada.",
            "Se a linha requer revisão, mencione isso. Se a evidência for insuficiente, diga o que está faltando.",
            "Retorne exatamente uma explicação por índice, com até 300 caracteres por texto.",
          ].join(" ") }] },
          contents: [{ parts: [{ text: JSON.stringify(rows) }] }],
          generationConfig: {
            maxOutputTokens: 8192,
            responseMimeType: "application/json",
            responseJsonSchema: {
              type: "array", minItems: rows.length, maxItems: rows.length,
              items: {
                type: "object", required: ["index", "texto"],
                properties: { index: { type: "integer" }, texto: { type: "string" } },
              },
            },
          },
        }),
      },
    );
    if (response.status === 429) return reply({ detail: "O Gemini atingiu o limite de uso. Tente novamente em instantes." }, 429);
    if (response.status === 401 || response.status === 403) {
      return reply({ detail: "Confira a chave do Gemini e as permissões do projeto." }, 502);
    }
    if (!response.ok) return reply({ detail: "O Gemini está indisponível. Tente novamente." }, 502);
    const explanations = explanationsFrom(await response.json(), rows.length);
    if (explanations) return reply({ explicacoes: explanations });
  } catch {
    if (timeout.aborted) return reply({ detail: "O Gemini demorou para responder. Tente novamente." }, 504);
  }
  return reply({ detail: "Não foi possível gerar as explicações. Tente novamente." }, 502);
}
