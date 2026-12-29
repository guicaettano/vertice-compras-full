import { useEffect, useRef, useState } from "react";
import { Sparkles } from "lucide-react";
import { demandResponse } from "@/lib/pixme-demand-result.mjs";

function numberOrNull(value) {
  if (typeof value !== "number" && !(typeof value === "string" && value.trim())) return null;
  return Number.isFinite(Number(value)) ? Number(value) : null;
}

// Only the indicators needed to explain this row leave the browser.
function indicators(line, item, period) {
  if (line) {
    const insufficient = line.situacao === "dados_insuficientes";
    return {
      agente:"demanda", situacao:line.situacao,
      unidade_pendente:!!line.unidade_demanda_nao_validada || !line.unidade || line.unidade === "?",
      janela_dias:line.resultado_cobertura?.adaptativa?.janela_dias ?? period,
      consumo_medio:insufficient ? undefined : numberOrNull(line.consumo_medio) ?? undefined,
      saldo:numberOrNull(line.saldo), vendas_periodo:numberOrNull(line.vendas_periodo),
      alvo:insufficient ? null : numberOrNull(line.alvo),
      quantidade:insufficient ? null : numberOrNull(line.quantidade),
    };
  }
  const {comparacao, oferta, ofertas} = item;
  const common = {agente:"comparacao", total_ofertas:ofertas.length};
  if (!comparacao || !oferta) return {...common, pendente:true};
  return {
    ...common, pendente:false, base_comparacao:comparacao.base_comparacao,
    melhor_custo_comparado:numberOrNull(comparacao.melhor_custo_comparado),
    quantidade_cotada:numberOrNull(oferta.quantidade_cotada),
    economia_percentual:numberOrNull(comparacao.economia_percentual),
  };
}

export default function PixmeExplanation({store, request, line, item, period}) {
  const [text,setText] = useState("");
  const [summary,setSummary] = useState("");
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const pending = useRef(null);
  useEffect(()=>()=>pending.current?.abort(),[]);

  async function explain() {
    if (pending.current || text) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    try {
      const response = await request("/api/pixme/demanda/explicacoes?loja_id="+encodeURIComponent(store),{
        method:"POST", headers:{"content-type":"application/json"}, store, signal:controller.signal,
        body:JSON.stringify(indicators(line,item,period)),
      });
      const result = await demandResponse(response);
      if (controller.signal.aborted) return;
      if (typeof result?.resumo === "string" && result.resumo.trim()) {
        setSummary(result.resumo.trim());
        setError("O GPT-6 Luna não respondeu a tempo ou está indisponível.");
        return;
      }
      if (typeof result?.explicacao !== "string" || !result.explicacao.trim()) throw new Error();
      setSummary("");
      setText(result.explicacao.trim());
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (failure.status === 429 && failure.resumo) setSummary(failure.resumo);
      setError(failure.status && failure.message ||
        "Não foi possível gerar a explicação. Tente novamente.");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
      pending.current = null;
    }
  }

  return <div className="pixme-explanation" aria-live="polite">
    {summary && <p><strong>Resumo automático do Vértice</strong> · {summary}</p>}
    {text ? <p><strong>GPT-6 Luna</strong> · {text}</p> :
      <button type="button" disabled={busy} onClick={explain}>
        <Sparkles size={14} aria-hidden="true"/>
        {busy ? "Gerando explicação…" : summary ? "Tentar de novo com GPT-6 Luna" : "Explicar com GPT-6 Luna"}
      </button>}
    {error && <p role="alert">{error}</p>}
  </div>;
}
