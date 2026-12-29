import { criarCotacao, historico, origemLocal } from "../../../lib/cotacoes";

export const runtime = "nodejs";

export async function GET() {
  return Response.json(await historico());
}

export async function POST(request) {
  if (!origemLocal(request)) return Response.json({ error: "Use o painel local para iniciar consultas." }, { status: 403 });
  const maximo = 5 * 1024 * 1024;
  if (Number(request.headers.get("content-length")) > maximo + 4096) {
    return Response.json({ error: "O Excel deve ter até 5 MB." }, { status: 413 });
  }
  const form = await request.formData().catch(() => null);
  const file = form?.get("planilha");
  if (!(file instanceof File) || !file.name.toLowerCase().endsWith(".xlsx") || !file.size || file.size > maximo) {
    return Response.json({ error: "Selecione um arquivo .xlsx de até 5 MB." }, { status: 400 });
  }
  const id = await criarCotacao(file);
  if (!id) return Response.json({ error: "Aguarde a cotação em andamento." }, { status: 409 });
  return Response.json({ id }, { status: 202 });
}
