const urgency = ["em_ruptura", "risco_de_ruptura", "reposicao_necessaria"];
const validNumber = value => Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER;

export function unitPending(row) {
  return !row.unidade || row.unidade === "?" || row.unidade_demanda_nao_validada === true;
}

export function dailyConsumption(row) {
  if (validNumber(row.consumo_medio)) return row.consumo_medio;
  const days = row.resultado_cobertura?.adaptativa?.janela_dias ?? row.janela_dias;
  return (row.vendas_periodo ?? -Infinity) / (days ?? 1);
}

export function validCandidate(item) {
  return item && urgency.includes(item.situacao) && validNumber(item.quantidade) && item.quantidade > 0 &&
    validNumber(item.saldo) && validNumber(item.alvo) && item.alvo >= 0 &&
    (item.vendas_periodo == null || validNumber(item.vendas_periodo)) &&
    (item.consumo_medio == null || (validNumber(item.consumo_medio) && item.consumo_medio >= 0)) &&
    typeof item.unidade_pendente === "boolean" &&
    (item.janela_dias == null || (Number.isInteger(item.janela_dias) && item.janela_dias > 0 && item.janela_dias <= 365));
}

function compare(a, b) {
  return urgency.indexOf(a.situacao) - urgency.indexOf(b.situacao) ||
    dailyConsumption(b) - dailyConsumption(a) || Number(a.unidade_pendente) - Number(b.unidade_pendente);
}

export function priorityCandidates(pages, janelaDias) {
  const candidates = pages.flat().map(row => {
    const item = {
      situacao:row.situacao, saldo:row.saldo, alvo:row.alvo, quantidade:row.quantidade,
      vendas_periodo:row.vendas_periodo, consumo_medio:row.consumo_medio, unidade_pendente:unitPending(row),
      janela_dias:row.resultado_cobertura?.adaptativa?.janela_dias ?? janelaDias,
    };
    return {row, item};
  }).filter(({item}) => validCandidate(item)).sort((a,b) => compare(a.item,b.item)).slice(0,50);
  return {rows:candidates.map(({row}) => row), itens:candidates.map(({item}) => item)};
}

export function localPriorities(items) {
  return items.map((_, index) => index).sort((a,b) => compare(items[a],items[b])).slice(0,5);
}
