import { proxyPurchase } from "@/lib/purchase-bridge.mjs";

async function dispatch(request, context) {
  const { path } = await context.params;
  return proxyPurchase(request, path);
}

export { dispatch as GET, dispatch as POST, dispatch as PATCH };
