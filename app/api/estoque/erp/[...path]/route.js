export async function GET(request, context) {
  const host = request.headers.get("host") || "";
  if (!/^(127\.0\.0\.1|localhost):\d+$/.test(host) ||
      !["same-origin", "none", null].includes(request.headers.get("sec-fetch-site"))) {
    return Response.json({detail:"Use o painel local."},{status:403});
  }
  const {path} = await context.params;
  if (!(path.length===1 && path[0]==="lojas") &&
      !(path.length===2 && ["rr-motos","rr-autopecas"].includes(path[0]) && ["estoque","mensal"].includes(path[1]))) {
    return Response.json({detail:"Caminho inválido."},{status:404});
  }
  try {
    const query = path[1]==="mensal" ? "?mes="+encodeURIComponent(new URL(request.url).searchParams.get("mes") || "") : "";
    const response = await fetch("http://127.0.0.1:8000/api/estoque/erp/"+path.join("/")+query, {
      cache:"no-store",signal:AbortSignal.timeout(120000)
    });
    return Response.json(await response.json(),{status:response.status,headers:{"Cache-Control":"no-store"}});
  } catch {
    return Response.json({detail:"Integração indisponível. Verifique a API local."},{status:502});
  }
}
