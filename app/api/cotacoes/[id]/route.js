import { analisarLinha, cotacao, decidir, origemLocal, planilha } from "../../../../lib/cotacoes";

export const runtime = "nodejs";

export async function GET(request, context) {
  const { id } = await context.params;
  const job = await cotacao(id);
  if (!job) return Response.json({ error: "Cotação não encontrada." }, { status: 404 });
  if (new URL(request.url).searchParams.has("exportar")) {
    if (!job.rows.length) return Response.json({ error: "A cotação ainda não tem itens." }, { status: 409 });
    const arquivo = await planilha(job);
    return new Response(arquivo, {
      headers: {
        "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "Content-Disposition": 'attachment; filename="cotacao-vertice.xlsx"',
      },
    });
  }
  return Response.json(job);
}

export async function PATCH(request, context) {
  if (!origemLocal(request)) return Response.json({ error: "Use o painel local para registrar decisões." }, { status: 403 });
  const { id } = await context.params;
  const data = await request.json().catch(() => null);
  if (!data || !(await decidir(id, data))) {
    return Response.json({ error: "Não foi possível registrar essa decisão." }, { status: 400 });
  }
  return Response.json(await cotacao(id));
}

export async function POST(request, context) {
  if (!origemLocal(request)) return Response.json({ error: "Use o painel local para analisar ofertas." }, { status: 403 });
  const { id } = await context.params;
  const data = await request.json().catch(() => null);
  if (!Number.isSafeInteger(data?.line)) return Response.json({ error: "Linha inválida." }, { status: 400 });
  try {
    const result = await analisarLinha(id, data.line);
    if (!result) return Response.json({ error: "Esta linha não tem ofertas pendentes para análise." }, { status: 409 });
    return Response.json(result);
  } catch (erro) {
    const mensagem = /^(Configure OPENAI_API_KEY|OpenAI|A análise|Resposta inválida)/.test(erro.message)
      ? erro.message : "Não foi possível concluir a análise.";
    return Response.json({ error: mensagem }, { status: 503 });
  }
}
