export function faixaCandidatos(row) {
  const precos = row.offers.map(o => Number(o.price)).filter(p => Number.isFinite(p) && p > 0);
  return precos.length ? { count: precos.length, minimum: Math.min(...precos), maximum: Math.max(...precos) } : null;
}

export function requisitosOferta(row, offer) {
  if (!offer || !row.quantity || Number(offer.price) <= 0 || !Number.isFinite(Number(offer.price))
      || row.quantity < (offer.minimum ?? 1) || (offer.balance != null && offer.balance < row.quantity)
      || ["OutOfStock", "SoldOut", "Discontinued"].includes(offer.stock)
      || !["Elegível", "Descrição diferente", "Disponibilidade da quantidade a confirmar"].includes(offer.reason)) return null;
  if (offer.reason === "Elegível") return { compatibility: false, stock: false };
  return {
    compatibility: offer.reason === "Descrição diferente",
    stock: offer.stock !== "InStock" || (offer.balance == null && row.quantity > 1),
  };
}
