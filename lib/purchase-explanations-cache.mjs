const key = cycleId => "vertice:explicacoes-compra:v1:" + cycleId;

export function validExplanations(explanations, count) {
  return Array.isArray(explanations) && explanations.length === count &&
    explanations.every(message => typeof message === "string" && message.trim() && message.length <= 320);
}

export function readPurchaseExplanations(cycleId, revision, count) {
  try {
    const saved = JSON.parse(localStorage.getItem(key(cycleId)));
    if (saved?.revision === revision && validExplanations(saved.explanations, count)) {
      return saved.explanations;
    }
  } catch {
    // A lista continua funcionando quando o armazenamento do navegador está indisponível.
  }
  return null;
}

export function savePurchaseExplanations(cycleId, revision, explanations) {
  try {
    localStorage.setItem(key(cycleId), JSON.stringify({revision, explanations}));
  } catch {
    // Mantém as explicações na página quando o navegador não consegue persistir o lote.
  }
}
