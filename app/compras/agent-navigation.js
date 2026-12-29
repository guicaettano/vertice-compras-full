import { ChartNoAxesCombined, ScanSearch } from "lucide-react";

const agents = [
  ["vendas", "Análise de demanda", ChartNoAxesCombined],
  ["comparacao", "Comparar preços", ScanSearch],
];

export default function AgentNavigation({page, busy, navigate}) {
  const current = page === "demanda" ? "vendas" : page;
  return <nav aria-label="Agentes do Vértice">
    <strong>Vértice</strong>
    <div className="mvp-nav">
      {agents.map(([id,label,Icon])=><button type="button" key={id} disabled={busy}
        aria-current={current===id ? "page" : undefined} onClick={()=>navigate(id)}>
        <Icon size={16} aria-hidden="true"/>{label}
      </button>)}
    </div>
  </nav>;
}
