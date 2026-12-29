import { proxyPixmeDemand } from "@/lib/pixme-demand.mjs";

async function dispatch(request, context) {
  const { path } = await context.params;
  return proxyPixmeDemand(request, path);
}

export { dispatch as GET, dispatch as POST };
