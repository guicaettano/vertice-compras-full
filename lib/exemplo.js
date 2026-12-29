const exemplos = [
  ["BKR5ES11", "Vela de ignição níquel NGK", 4, 20.37, "Revisar disponibilidade", "Disponível em outras filiais", 4],
  ["C6HSA", "Vela de ignição NGK", 1, 14.12, "Revisar disponibilidade", "Disponível em outras filiais", 1],
  ["M406", "Corrente de comando Riffel 94L", 1, 34.28, "Saldo insuficiente", "OutOfStock", 1],
  ["AM-110", "Filtro de ar para Biz 110i", 6, 16.9, "Cotado", "InStock", 1],
  ["FZ-160", "Pastilha de freio dianteira CG 160", 3, 28.5, "Cotado", "InStock", 1],
];

export const example = {
  id: "exemplo",
  name: "Lista de reposição.xlsx",
  status: "done",
  total: exemplos.length,
  rows: exemplos.map(([code, description, quantity, price, status, stock, minimum], index) => {
    const unavailable = stock === "OutOfStock";
    const matchesStock = stock === "InStock";
    const url = `https://loja.realduasrodas.com.br/products/search?page=0&q=${code}`;
    return {
      line: index + 2, code, description, quantity, status,
      unitPrice: unavailable ? null : price,
      subtotal: unavailable ? null : Math.round(quantity * price * 100) / 100,
      url, offers: [{
        title: description, code, price, url, stock, minimum,
        balance: matchesStock ? 12 : null, branch: "Vitória da Conquista",
        reason: matchesStock ? "Elegível" : unavailable ? "Saldo insuficiente" : "Disponibilidade da quantidade a confirmar",
      }],
    };
  }),
  decisions: {},
};
