import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, readFile, readdir, writeFile, rename } from "node:fs/promises";
import { join } from "node:path";
import { randomUUID } from "node:crypto";
import { example } from "./exemplo";
import { faixaCandidatos, requisitosOferta } from "./ofertas";

const pasta = join(/* turbopackIgnore: true */ process.cwd(), ".cotacoes");
const processo = globalThis.__verticeProcesso ??= { active: null };
const idValido = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

export function origemLocal(request) {
  const origin = request.headers.get("origin");
  const host = request.headers.get("host") || "";
  return /^(127\.0\.0\.1|localhost)(?::\d+)?$/.test(host)
    && request.headers.get("sec-fetch-site") !== "cross-site"
    && (!origin || origin === `http://${host}`);
}

async function lerJson(arquivo, padrao = null) {
  try {
    return JSON.parse(await readFile(arquivo, "utf8"));
  } catch (erro) {
    if (erro.code === "ENOENT") return padrao;
    throw erro;
  }
}

export async function cotacao(id) {
  if (id !== "exemplo" && !idValido.test(id)) return null;
  const dir = join(pasta, id);
  const decisions = await lerJson(join(dir, "decisoes.json"), {});
  if (id === "exemplo") return { ...example, decisions };
  const meta = await lerJson(join(dir, "meta.json"));
  if (!meta) return null;
  const estado = await lerJson(join(dir, "resultado.json"), { status: "running", total: 0, rows: [] });
  if (["running", "login"].includes(estado.status) && processo.active !== id) {
    estado.status = "error";
    estado.error = "A execução foi interrompida. Você pode exportar os itens já consultados.";
  }
  return { ...meta, ...estado, decisions };
}

export async function historico() {
  await mkdir(pasta, { recursive: true });
  const arquivos = await readdir(pasta);
  const lista = await Promise.all(arquivos.filter(id => idValido.test(id)).map(cotacao));
  return lista.filter(Boolean).sort((a, b) => b.createdAt.localeCompare(a.createdAt)).map(({id, name, status, total, createdAt}) => ({
    id, name, status, total, createdAt,
  }));
}

function python(args, script = "cotacao_web.py", options = {}) {
  const caminho = process.platform === "win32" ? [".venv", "Scripts", "python.exe"] : [".venv", "bin", "python"];
  const local = join(/* turbopackIgnore: true */ process.cwd(), ...caminho);
  return spawn(process.env.PROCUREMENT_PYTHON || (existsSync(local) ? local : "python"), [script, ...args], {
    cwd: process.cwd(),
    env: { ...process.env, PYTHONUTF8: "1" },
    windowsHide: true,
    ...options,
  });
}

export async function criarCotacao(file) {
  if (processo.active) return null;
  const id = randomUUID();
  processo.active = id;
  const dir = join(pasta, id);
  try {
    await mkdir(dir, { recursive: true });
    await writeFile(join(dir, "entrada.xlsx"), Buffer.from(await file.arrayBuffer()));
    await writeFile(join(dir, "meta.json"), JSON.stringify({
      id, name: file.name, createdAt: new Date().toISOString(),
    }));
    const child = python([dir]);
    child.stderr.on("data", chunk => console.error(String(chunk)));
    child.stdout.resume();
    child.stdin.end();
    child.once("error", erro => console.error(erro));
    child.once("close", () => { if (processo.active === id) processo.active = null; });
    return id;
  } catch (erro) {
    processo.active = null;
    throw erro;
  }
}

export async function decidir(id, data) {
  const job = await cotacao(id);
  const line = job?.rows.find(row => row.line === data.line);
  if (!line || job.status !== "done") return false;
  const decisions = job.decisions;
  if (data.action === "clear") {
    delete decisions[line.line];
  } else if (data.action === "dismiss") {
    decisions[line.line] = { label: "Dispensado" };
  } else if (data.action === "approve" && Number.isInteger(data.offer)) {
    const option = line.offers[data.offer];
    const requisitos = requisitosOferta(line, option);
    if (!requisitos || (requisitos.compatibility && data.confirmedCompatibility !== true)
        || (requisitos.stock && data.confirmedStock !== true)) return false;
    decisions[line.line] = {
      label: "Aprovado", offer: data.offer,
      manual: requisitos.compatibility || requisitos.stock,
    };
  } else {
    return false;
  }
  const dir = join(pasta, id);
  await mkdir(dir, { recursive: true });
  const tmp = join(dir, `decisoes-${randomUUID()}.tmp`);
  await writeFile(tmp, JSON.stringify(decisions));
  await rename(tmp, join(dir, "decisoes.json"));
  return true;
}

export function planilha(job) {
  return new Promise((resolve, reject) => {
    const child = python(["exportar"]);
    const chunks = [];
    child.stdout.on("data", chunk => chunks.push(chunk));
    child.stderr.on("data", chunk => console.error(String(chunk)));
    child.once("error", reject);
    child.once("close", code => code === 0 ? resolve(Buffer.concat(chunks)) : reject(new Error("Falha ao gerar planilha")));
    child.stdin.on("error", reject);
    const rows = job.rows.map(row => ({ ...row, candidatePrices: faixaCandidatos(row) }));
    child.stdin.end(JSON.stringify({ rows, decisions: job.decisions }));
  });
}

const analisesEmCurso = new Map();

function compararOfertas(item) {
  return new Promise((resolve, reject) => {
    const child = python([], "revisao_ia.py", { timeout: 120000 });
    const chunks = [];
    child.stdout.on("data", chunk => chunks.push(chunk));
    child.stderr.resume();
    child.once("error", reject);
    child.stdin.on("error", reject);
    child.once("close", code => {
      if (code === 3) return reject(new Error("OpenAI recusou a chave de API configurada no servidor."));
      if (code === 4) return reject(new Error("OpenAI informou um limite de uso. Confira a cota da API e tente novamente."));
      if (code === 2) return reject(new Error("A análise não trouxe evidências válidas. Tente novamente."));
      if (code !== 0) return reject(new Error("OpenAI indisponível. Confira a conexão e o modelo configurado e tente novamente."));
      try { resolve(JSON.parse(Buffer.concat(chunks).toString("utf8"))); }
      catch { reject(new Error("Resposta inválida da OpenAI.")); }
    });
    child.stdin.end(JSON.stringify(item));
  });
}

export async function analisarLinha(id, line) {
  const job = await cotacao(id);
  const row = job?.rows.find(item => item.line === line);
  if (!row || job.status !== "done") return null;
  const ofertas = row.offers.flatMap((offer, index) => {
    const requisitos = requisitosOferta(row, offer);
    if (!requisitos?.compatibility && !requisitos?.stock) return [];
    return [{ oferta: index, titulo: offer.title, codigo: offer.code, motivo: offer.reason,
      estoque: offer.stock, saldo: offer.balance, minimo: offer.minimum }];
  });
  if (!ofertas.length) return null;
  const dir = join(pasta, id);
  const arquivo = join(dir, `analise-${line}.json`);
  const salva = await lerJson(arquivo);
  if (salva) return salva;
  if (!process.env.OPENAI_API_KEY?.trim()) throw new Error("Configure OPENAI_API_KEY no servidor e reinicie o painel para habilitar a análise.");
  if (!analisesEmCurso.has(arquivo)) {
    const tarefa = async () => {
      const analise = await compararOfertas({ pedido: row.description, codigo: row.code, quantidade: row.quantity, ofertas });
      await mkdir(dir, { recursive: true });
      const tmp = join(dir, `analise-${randomUUID()}.tmp`);
      await writeFile(tmp, JSON.stringify(analise));
      await rename(tmp, arquivo);
      return analise;
    };
    analisesEmCurso.set(arquivo, tarefa().finally(() => analisesEmCurso.delete(arquivo)));
  }
  return analisesEmCurso.get(arquivo);
}
