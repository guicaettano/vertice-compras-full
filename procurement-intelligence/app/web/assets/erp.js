async function supabase(config, path, { token, body, signal } = {}) {
  const response = await fetch(config.url + path, {
    method: body ? "POST" : "GET",
    headers: {
      apikey: config.public_key,
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    signal,
    cache: "no-store",
    redirect: "error",
  });
  if (!response.ok) {
    const error = new Error(body ? "Confira seu login do Estoque Operator." : "Não foi possível consultar o catálogo.");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

export async function signInErp(config, email, password) {
  const session = await supabase(config, "/auth/v1/token?grant_type=password", { body: { email, password } });
  if (!session.access_token) throw new Error("O Supabase não retornou uma sessão.");
  return session.access_token;
}

function getRows(config, table, filters, options) {
  return supabase(config, `/rest/v1/${table}?${new URLSearchParams(filters)}`, options);
}

export async function findErpProducts(config, token, offer, signal) {
  const keys = [["barcode", offer.ean], ["reference", offer.referencia]]
    .filter(([, value]) => value && /^[\p{L}\p{N}./-]{2,64}$/u.test(value));
  if (!keys.length) return { hasKeys: false, products: [], stores: 0 };

  const options = { token, signal };
  const stores = await getRows(config, "stores", { select: "id,name,provider", provider: "in.(cci,tagplus)" }, options);
  const products = await Promise.all(stores.map(async (store) => {
    const fields = "id,external_id,description,reference,barcode,stock,cost_price,synced_at";
    const rows = await Promise.all(keys.map(([column, value]) => getRows(config, "erp_products", {
      select: fields, store_id: `eq.${store.id}`, provider: `eq.${store.provider}`,
      [column]: column === "reference" ? `ilike.${value}` : `eq.${value}`,
      order: "id", limit: "10",
    }, options)));
    const byId = new Map();
    rows.forEach((matches, index) => matches.forEach((row) => {
      if (!byId.has(row.id)) byId.set(row.id, {
        ...row, provider: store.provider, store: store.name, matchedBy: [],
      });
      byId.get(row.id).matchedBy.push(keys[index][0] === "barcode" ? "EAN" : "Referência");
    }));
    return [...byId.values()];
  }));
  return { hasKeys: true, products: products.flat(), stores: stores.length };
}
