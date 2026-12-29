import { localPriorities, validCandidate } from "./pixme-priorities.mjs";

// Somente o BFF, após confirmar o dono da loja. Nunca encaminhe um documento ou texto livre.
const situations = new Set([
  "em_ruptura", "risco_de_ruptura", "reposicao_necessaria",
  "estoque_saudavel", "estoque_excessivo", "dados_insuficientes",
]);
const numeric = value => Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER;
const optional = value => value == null || numeric(value);
const nonnegative = value => value == null || (numeric(value) && value >= 0);

function evidence(item) {
  if (!item || typeof item !== "object" || Array.isArray(item)) return null;
  if (item.agente === "demanda") {
    const {saldo, alvo, quantidade, vendas_periodo, situacao, unidade_pendente, consumo_medio, janela_dias} = item;
    if (!situations.has(situacao) || typeof unidade_pendente !== "boolean" ||
        !nonnegative(consumo_medio) || (janela_dias != null && (!Number.isInteger(janela_dias) || janela_dias < 1 || janela_dias > 365)) ||
        !optional(saldo) || !optional(vendas_periodo) || !nonnegative(alvo) || !nonnegative(quantidade)) return null;
    const row = {situacao, saldo, vendas_periodo, unidade_pendente, janela_dias};
    // Os zeros técnicos de uma linha pendente não representam metas de estoque.
    if (situacao === "dados_insuficientes") return row;
    if (saldo == null || alvo == null || quantidade == null) return null;
    return {...row, alvo, quantidade, consumo_medio};
  }
  if (item.agente === "comparacao") {
    const {total_ofertas, pendente, base_comparacao, melhor_custo_comparado, quantidade_cotada, economia_percentual} = item;
    if (!Number.isSafeInteger(total_ofertas) || total_ofertas < 1 || typeof pendente !== "boolean") return null;
    if (pendente) return {total_ofertas, pendente};
    if (total_ofertas < 2 || !["preco_unitario", "custo_unitario_completo"].includes(base_comparacao) ||
        melhor_custo_comparado == null || !nonnegative(melhor_custo_comparado) || !nonnegative(quantidade_cotada) ||
        !nonnegative(economia_percentual) || economia_percentual > 1) return null;
    return {total_ofertas, pendente, base_comparacao, melhor_custo_comparado, quantidade_cotada,
      economia_em_porcentagem: economia_percentual == null ? null : Number((100 * economia_percentual).toFixed(4))};
  }
  return null;
}

function instructions(row) {
  if (row.situacao) return "Explique a situação de estoque. Alvo é o estoque desejado e quantidade é a sugestão de reposição. " +
    "Consumo médio é a taxa diária calculada pelo Vértice. Use somente a janela informada. Se faltarem dados, ressalte que não há sugestão confiável. " +
    (row.unidade_pendente ? "unidade_pendente é unidade de medida não confirmada, nunca quantidade faltante. Lembre de confirmar a unidade de medida no ERP." : "");
  if (row.pendente) return "Explique que a comparação está pendente. Não escolha oferta nem suponha a causa.";
  const base = row.base_comparacao === "preco_unitario"
    ? "A comparação usa somente o preço unitário anunciado. Ressalte que podem faltar custos comerciais. "
    : "A comparação usa o custo unitário completo, que já inclui ajustes comerciais. ";
  return base + "A economia percentual é relativa à próxima oferta elegível. " +
    "A quantidade cotada não é uma recomendação de compra. Não presuma moeda nem equivalência técnica.";
}

// Atenua rajadas por proprietário nesta instância. A cota global pertence ao provedor.
const attempts = new Map();
function reserve(owner) {
  const now = Date.now();
  const recent = (attempts.get(owner) ?? []).filter(time => now - time < 60000);
  if (recent.length >= 12) return false;
  attempts.set(owner, [...recent, now]);
  return true;
}

const reply = (status, body) => Response.json(body, {status, headers:{"Cache-Control":"private, no-store"}});
const limited = (row, detail) => reply(429, {detail, resumo:localSummary(row)});
const unavailable = () => reply(502, {detail:"Não foi possível gerar a explicação do GPT-6 Luna. Tente novamente."});

// Apenas os indicadores validados. Nunca deduza uma recomendação, moeda ou causa.
const number = value => value.toLocaleString("pt-BR",{maximumSignificantDigits:17});
function localSummary(row) {
  if (row.situacao) {
    const sentences = [];
    if (row.vendas_periodo != null) {
      const period = row.janela_dias ? `em ${row.janela_dias} dias` : "no período";
      sentences.push(`A quantidade vendida ${period} foi ${number(row.vendas_periodo)}.`);
    }
    if (row.saldo != null) sentences.push(`Saldo atual de ${number(row.saldo)}.`);
    if (row.situacao === "dados_insuficientes") {
      sentences.push("Os dados são insuficientes para sugerir uma reposição confiável.");
    } else {
      sentences.push(`Para um estoque alvo de ${number(row.alvo)}, a reposição sugerida é de ${number(row.quantidade)}.`);
    }
    if (row.unidade_pendente) sentences.push("Confirme a unidade no ERP antes de cotar.");
    return sentences.join(" ");
  }
  if (row.pendente) return "A comparação está pendente. Confira as ofertas e o motivo indicado antes de escolher.";
  const cost = number(row.melhor_custo_comparado);
  const summary = row.base_comparacao === "preco_unitario"
    ? `O melhor preço unitário anunciado foi ${cost}. Outros custos podem ficar de fora.`
    : `O menor custo unitário completo foi ${cost}, já com os ajustes comerciais.`;
  return row.economia_em_porcentagem == null ? summary :
    summary + ` A economia em relação à próxima oferta elegível é de ${number(row.economia_em_porcentagem)}%.`;
}

function completedText(result) {
  if (result?.status !== "completed" || !Array.isArray(result.output)) return "";
  const messages = result.output.filter(item => item.type === "message" && item.role === "assistant");
  if (messages.length !== 1 || messages[0].status !== "completed") return "";
  const parts = messages[0].content;
  if (!Array.isArray(parts) || parts.some(part => part.type !== "output_text" || typeof part.text !== "string")) return "";
  return parts.map(part => part.text).join("").trim();
}

function priorityReason(item) {
  const status = {
    em_ruptura:"Em ruptura", risco_de_ruptura:"Risco de ruptura", reposicao_necessaria:"Reposição necessária",
  }[item.situacao];
  const sales = item.vendas_periodo == null ? "" :
    ` ${number(item.vendas_periodo)} vendidos${item.janela_dias ? " em " + item.janela_dias + " dias" : " no período"}.`;
  return `${status}. Saldo ${number(item.saldo)} de um alvo de ${number(item.alvo)}.${sales}`;
}

export async function prioritizePixmeItems(payload, owner, signal) {
  const items = payload?.itens;
  if (!Array.isArray(items) || !items.length || items.length > 50 || !items.every(validCandidate)) {
    return reply(400, {detail:"Envie de 1 a 50 itens com reposição positiva e dados válidos."});
  }
  const result = (indices, origem) => reply(200, {
    indices, origem, motivos:indices.map(index => priorityReason(items[index])),
  });
  const fallback = () => signal.aborted ? unavailable() : result(localPriorities(items), "vertice");
  const key = process.env.OPENAI_API_KEY?.trim();
  if (signal.aborted || !key || !reserve(owner)) return fallback();
  const rows = items.map(({situacao, saldo, alvo, quantidade, vendas_periodo, unidade_pendente, janela_dias, consumo_medio}, index) =>
    ({index, situacao, saldo, alvo, quantidade, vendas_periodo, unidade_pendente, janela_dias, consumo_medio}));
  const count = Math.min(items.length, 5);
  const timeout = AbortSignal.timeout(10000);
  try {
    const response = await fetch("https://api.openai.com/v1/responses", {
      method:"POST", redirect:"error", cache:"no-store", signal:AbortSignal.any([signal, timeout]),
      headers:{"content-type":"application/json", authorization:"Bearer "+key},
      body:JSON.stringify({
        model:"gpt-6-luna", store:false, reasoning:{effort:"none"}, max_output_tokens:256,
        instructions:`Selecione os ${count} produtos mais urgentes para reposição, em ordem de prioridade. ` +
          "Considere ruptura, risco de falta, proporção entre saldo e alvo e consumo_medio diário. " +
          "Use vendas_periodo dividido por janela_dias apenas quando faltar consumo_medio e a janela estiver disponível. " +
          "Considere a unidade de medida pendente como incerteza. Use apenas os indicadores recebidos. " +
          'Responda somente com JSON no formato {"indices":[0,1]} usando os índices index, sem repetição.',
        input:"Selecione os índices e responda em JSON. Candidatos:\n"+JSON.stringify(rows),
        text:{format:{type:"json_object"}},
      }),
    });
    if (!response.ok) return fallback();
    const text = completedText(await response.json());
    if (signal.aborted || timeout.aborted || text.length > 512) return fallback();
    const {indices} = JSON.parse(text);
    if (!Array.isArray(indices) || indices.length !== count || new Set(indices).size !== count ||
        !indices.every(index => Number.isInteger(index) && index >= 0 && index < items.length)) return fallback();
    return result(indices, "luna");
  } catch {
    return fallback();
  }
}

export async function explainPixmeItem(item, owner, signal) {
  const row = evidence(item);
  if (!row) return reply(400, {detail:"Dados insuficientes ou inválidos para explicar este item."});
  const key = process.env.OPENAI_API_KEY?.trim();
  if (!key) return reply(503, {detail:"A integração com a OpenAI não está configurada."});
  if (signal.aborted) return unavailable();
  if (!reserve(owner)) return limited(row, "Limite de explicações atingido. Tente novamente em um minuto.");
  const timeout = AbortSignal.timeout(10000);
  const fallback = () => signal.aborted ? unavailable() : reply(200, {resumo:localSummary(row)});
  try {
    const response = await fetch("https://api.openai.com/v1/responses", {
      method:"POST", redirect:"error", cache:"no-store", signal:AbortSignal.any([signal, timeout]),
      headers:{"content-type":"application/json", authorization:"Bearer "+key},
      body:JSON.stringify({
        model:"gpt-6-luna", store:false, reasoning:{effort:"none"}, max_output_tokens:512,
        instructions:"Responda em português brasileiro, em até três frases curtas, sem Markdown. " +
          "Explique somente o resultado recebido. Não recalcule nem altere decisões. Dados ausentes são desconhecidos. " +
          instructions(row),
        input:JSON.stringify(row),
      }),
    });
    if (response.status === 408 || response.status >= 500) return fallback();
    if (signal.aborted) return unavailable();
    if (response.status === 429) return limited(row, "A OpenAI atingiu o limite de uso. Tente novamente mais tarde.");
    if (!response.ok) return unavailable();
    const result = await response.json();
    if (signal.aborted || timeout.aborted) return fallback();
    const text = completedText(result);
    if (!text || text.length > 800) return fallback();
    return reply(200, {explicacao:text});
  } catch {
    return fallback();
  }
}
