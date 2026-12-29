"use client";

import { useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Bot,
  Boxes,
  CheckCircle2,
  Play,
  RefreshCw,
  ScanSearch,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Wallet,
} from "lucide-react";

const STORES = {
  "rr-motos": "R&R Motos · CCI",
  "rr-autopecas": "R&R Autopeças · TagPlus",
};

const AGENT_ICONS = {
  estoque: Boxes,
  cotacao: ScanSearch,
  comprador: Wallet,
  coordenador: Bot,
};

function brlCents(cents) {
  if (cents == null) return "Indisponível";
  return (cents / 100).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
}

async function apiCall(path, data, method) {
  const headers = {};
  if (data) headers["content-type"] = "application/json";
  const response = await fetch("/api/compras/v1/" + path, {
    cache: "no-store",
    method: method || (data ? "POST" : "GET"),
    headers,
    body: data ? JSON.stringify(data) : undefined,
  });
  const payload = await response.json();
  if (!response.ok) {
    const detail = payload.detail;
    const msg = typeof detail === "string"
      ? detail
      : Array.isArray(detail)
        ? detail.map(d => (d.loc?.slice(1).join(" · ") || "Campo") + ": " + d.msg).join(". ")
        : detail?.message || "Não foi possível concluir a operação.";
    throw new Error(msg);
  }
  return payload;
}

export default function AgentsPanel({ onOpenCycle }) {
  const [tab, setTab] = useState("visao");
  const [store, setStore] = useState("");
  const [author, setAuthor] = useState("Comprador");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [overview, setOverview] = useState(null);
  const [agentsData, setAgentsData] = useState(null);
  const [executions, setExecutions] = useState([]);
  const [decisions, setDecisions] = useState([]);
  const [policies, setPolicies] = useState(null);

  // Assistente de compras
  const [objective, setObjective] = useState("");
  const [assistantRun, setAssistantRun] = useState(null);

  // Política em linguagem natural
  const [policyText, setPolicyText] = useState(
    "Quero manter cobertura de 30 dias e receber um alerta sempre que uma peça aumentar mais de 10%."
  );
  const [policyEval, setPolicyEval] = useState(null);
  const [approver, setApprover] = useState("");

  useEffect(() => {
    const savedStore = sessionStorage.getItem("vertice-agentes-loja");
    if (Object.hasOwn(STORES, savedStore)) setStore(savedStore);
  }, []);

  useEffect(() => {
    if (!store) return;
    sessionStorage.setItem("vertice-agentes-loja", store);
    const id = sessionStorage.getItem("vertice-agentes-execucao-" + store);
    if (!id) return;
    let active = true;
    apiCall("agentes/execucoes/" + id).then(run => {
      if (active && run.loja_id === store) setAssistantRun(run);
    }).catch(() => {
      if (active) sessionStorage.removeItem("vertice-agentes-execucao-" + store);
    });
    return () => { active = false; };
  }, [store]);

  useEffect(() => {
    if (assistantRun?.loja_id === store) {
      sessionStorage.setItem("vertice-agentes-execucao-" + store, assistantRun.id);
    }
  }, [assistantRun, store]);

  async function refreshAll(targetStore = store) {
    setLoading(true);
    setError("");
    try {
      if (!targetStore) {
        setAgentsData(await apiCall("agentes"));
        return;
      }
      const [ov, ag, ex, dec, pol] = await Promise.all([
        apiCall("visao-geral?loja_id=" + targetStore),
        apiCall("agentes?loja_id=" + targetStore),
        apiCall("agentes/execucoes?loja_id=" + targetStore),
        apiCall("decisoes?loja_id=" + targetStore + "&estado=aberta"),
        apiCall("politicas?loja_id=" + targetStore),
      ]);
      setOverview(ov);
      setAgentsData(ag);
      setExecutions(ex);
      setDecisions(dec);
      setPolicies(pol);
    } catch (e) {
      setError(e.message || "Falha ao consultar a API local de agentes.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refreshAll(store);
  }, [store]);

  useEffect(() => {
    if (!busy || !store) return;
    let stopped = false;
    let pending = false;
    const interval = setInterval(async () => {
      if (pending) return;
      pending = true;
      try {
        const runs = await apiCall("agentes/execucoes?loja_id=" + store);
        if (!stopped) setExecutions(runs);
      } catch {
        // A resposta da operação principal informa eventuais falhas.
      } finally {
        pending = false;
      }
    }, 1500);
    return () => {
      stopped = true;
      clearInterval(interval);
    };
  }, [busy, store]);

  async function runAssistant(e) {
    e.preventDefault();
    if (!objective.trim()) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const run = await apiCall("assistente", {
        objetivo: objective.trim(),
        loja_id: store || null,
        autor: author.trim() || "Comprador",
        idempotency_key: crypto.randomUUID(),
      });
      setAssistantRun(run);
      setStore(run.loja_id);
      setNotice(`Execução ${run.id} finalizada com estado '${run.estado}'.`);
      await refreshAll(run.loja_id);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function runSingleAgent(agentId) {
    if (!store) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const defaultGoals = {
        estoque: `Analise o estoque da ${STORES[store]} e calcule necessidades de reposição.`,
        cotacao: `Verifique fornecedores, ofertas existentes e lacunas da ${STORES[store]}.`,
        comprador: `Compare ofertas elegíveis e simule cenários comerciais para ${STORES[store]}.`,
      };
      const run = await apiCall(`agentes/${agentId}/executar`, {
        loja_id: store,
        objetivo: defaultGoals[agentId] || `Executar ${agentId} para ${STORES[store]}`,
        autor: author.trim() || "Comprador",
        idempotency_key: crypto.randomUUID(),
      });
      setAssistantRun(run);
      setNotice(`Agente ${agentId} finalizado (${run.estado}).`);
      await refreshAll(store);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function controlExecution(execId, action) {
    setError("");
    try {
      const updated = await apiCall(`agentes/execucoes/${execId}/${action}`, {
        autor: author.trim() || "Comprador",
      });
      if (assistantRun?.id === execId) setAssistantRun(updated);
      setNotice(`Execução ${execId}: ação '${action}' aplicada.`);
      await refreshAll(store);
    } catch (e) {
      setError(e.message);
    }
  }

  async function openExecution(id) {
    try {
      setAssistantRun(await apiCall("agentes/execucoes/" + id));
      setTab("assistente");
    } catch (e) {
      setError(e.message);
    }
  }

  async function simulatePolicy(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const res = await apiCall("politicas/avaliar", {
        loja_id: store,
        autor: author.trim() || "Comprador",
        instrucao: policyText.trim(),
        salvar_rascunho: true,
      });
      setPolicyEval(res);
      setNotice("Simulação concluída. Revise as diferenças e confirme para publicar.");
      await refreshAll(store);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function publishPolicyDraft(policyId) {
    if (!approver.trim()) {
      setError("Informe o responsável pela aprovação antes de publicar a política.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await apiCall(`politicas/${policyId}/publicar`, {
        aprovador: approver.trim(),
        confirmado: true,
        nota: "Publicação confirmada no painel Vértice.",
      });
      setPolicyEval(null);
      setNotice("Nova versão da política publicada para os próximos ciclos.");
      await refreshAll(store);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function resolveDecision(decision, action) {
    setBusy(true);
    setError("");
    try {
      const cycle = await apiCall("ciclos/" + decision.ciclo_id);
      await apiCall(`decisoes/${decision.id}/resolver`, {
        acao: action,
        motivo: "Decisão registrada na Central de Decisões",
        autor: author.trim() || "Comprador",
        versao_esperada: cycle.versao,
        versao_reposicao: cycle.versao_reposicao,
      });
      setNotice("Pendência atualizada com rastreabilidade.");
      await refreshAll(store);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const provider = overview?.provedor || agentsData?.provedor;
  const metrics = overview?.metricas;
  const visibleAgents = (agentsData?.agentes || []).filter(a => a.id !== "coordenador");
  const assistantResult = assistantRun?.resultado;

  return (
    <section className="agents-hub" aria-label="Plataforma de Agentes Vértice">
      <article>
        <header>
          <div>
            <small>AGENTES INTELIGENTES · DIDERO / LIO WORKFLOW</small>
            <h2>Central de Operações de Compras</h2>
          </div>
          <div className="hub-controls">
            <label>
              Loja
              <select value={store} onChange={e => {
                setAssistantRun(null);
                setOverview(null);
                setExecutions([]);
                setDecisions([]);
                setPolicies(null);
                setStore(e.target.value);
              }} disabled={busy}>
                <option value="" disabled>Selecione a loja</option>
                {Object.entries(STORES).map(([id, label]) => (
                  <option key={id} value={id}>{label}</option>
                ))}
              </select>
            </label>
            <label>
              Responsável
              <input value={author} onChange={e => setAuthor(e.target.value)} maxLength={150} disabled={busy} />
            </label>
            <button type="button" onClick={() => refreshAll(store)} disabled={loading || busy}>
              <RefreshCw size={15} /> Atualizar
            </button>
          </div>
        </header>

        {provider && (
          <p className="provider-banner">
            <ShieldCheck size={16} />
            {provider.ia_configurada
              ? `Provedor de IA ativo: ${provider.modo_provedor} (${provider.modelo}).`
              : "Modo determinístico ativo. A execução usa ferramentas e regras programadas."}
          </p>
        )}

        <div className="hub-tabs" role="tablist" aria-label="Áreas do Vértice">
          {[
            ["visao", "Visão geral"],
            ["assistente", "Assistente de compras"],
            ["agentes", "Agentes e políticas"],
            ["decisoes", `Central de decisões (${decisions.length})`],
          ].map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={tab === key}
              onClick={() => setTab(key)}
            >
              {label}
            </button>
          ))}
        </div>
      </article>

      {error && <article role="alert">{error}</article>}
      {notice && <div role="status">{notice}</div>}

      {tab === "visao" && (
        <article>
          <small>VISÃO GERAL DA LOJA · {STORES[store]}</small>
          <h2>Indicadores operacionais reais</h2>
          <div className="kpi-grid">
            <div className="kpi-card"><span>Produtos em ruptura</span><strong>{metrics?.produtos_em_ruptura ?? "—"}</strong></div>
            <div className="kpi-card"><span>Necessidades de reposição</span><strong>{metrics?.necessidades_reposicao ?? "—"}</strong></div>
            <div className="kpi-card"><span>Valor planejado</span><strong>{brlCents(metrics?.valor_planejado_centavos)}</strong></div>
            <div className="kpi-card"><span>Economia estimada</span><strong>{brlCents(metrics?.economia_estimada_centavos)}</strong></div>
            <div className="kpi-card"><span>Compras em andamento</span><strong>{metrics?.compras_em_andamento ?? "—"}</strong></div>
            <div className="kpi-card"><span>Pendências abertas</span><strong>{metrics?.pendencias_abertas ?? "—"}</strong></div>
          </div>

          <h3>Atividade recente dos agentes</h3>
          {!overview?.atividade_recente?.length ? (
            <p>{store ? "Nenhuma execução registrada para esta loja ainda." : "Selecione uma loja para consultar a atividade."}</p>
          ) : (
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>Agente</th>
                    <th>Objetivo</th>
                    <th>Estado</th>
                    <th>Modo</th>
                    <th>Ferramentas</th>
                    <th>Ações</th>
                  </tr>
                </thead>
                <tbody>
                  {overview.atividade_recente.map(run => (
                    <tr key={run.id}>
                      <td><strong>{run.agente_id}</strong></td>
                      <td>{run.objetivo}</td>
                      <td>{run.estado}</td>
                      <td>{run.modo_provedor}</td>
                      <td>{run.consumo?.chamadas_ferramentas ?? 0}</td>
                      <td>
                        <button type="button" onClick={() => openExecution(run.id)}>Ver execução</button>
                        {run.ciclo_id && (
                          <button type="button" onClick={() => onOpenCycle(run.ciclo_id)}>Abrir ciclo</button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </article>
      )}

      {tab === "assistente" && (
        <article>
          <small>COORDENADOR VÉRTICE</small>
          <h2><Sparkles size={18} /> Assistente de compras</h2>
          <p>Descreva o objetivo em linguagem natural. O coordenador identifica loja, política, ciclo existente e aciona os agentes permitidos.</p>
          <form onSubmit={runAssistant} className="assistant-form">
            <textarea
              rows={3}
              value={objective}
              onChange={e => setObjective(e.target.value)}
              placeholder="Ex.: Analise o estoque da R&R Motos e prepare uma compra de até R$ 15 mil."
              disabled={busy}
            />
            <button className="go" type="submit" disabled={busy || !objective.trim()}>
              <Play size={15} /> {busy ? "Executando coordenador..." : "Executar objetivo"}
            </button>
          </form>

          {busy && executions.some(run => run.estado === "executando") && (
            <ul aria-live="polite">
              {executions.filter(run => run.estado === "executando").map(run => (
                <li key={run.id}>
                  {run.etapa_atual || "Iniciando"} · {run.consumo?.chamadas_ferramentas ?? 0} ferramentas
                  <button type="button" onClick={() => controlExecution(run.id, "cancelar")}>Cancelar</button>
                </li>
              ))}
            </ul>
          )}

          {assistantRun && (
            <div className="assistant-output">
              <div className="candidate">
                <div>
                  <small>ESTADO DA EXECUÇÃO</small>
                  <h3>{assistantRun.estado} · {assistantRun.modo_provedor}</h3>
                  <p><strong>Objetivo interpretado:</strong> {assistantResult?.objetivo_interpretado || assistantRun.objetivo}</p>
                  <p><strong>Loja selecionada:</strong> {assistantRun.loja_id}</p>
                  <p><strong>Etapa atual:</strong> {assistantRun.etapa_atual}</p>
                  {assistantRun.motivo_interrupcao && (
                    <p className="conflict"><strong>Motivo da interrupção:</strong> {assistantRun.motivo_interrupcao}</p>
                  )}
                </div>
                <div>
                  <small>PARÂMETROS E CONSUMO</small>
                  <p><strong>Parâmetros:</strong> {JSON.stringify(assistantRun.parametros)}</p>
                  <p><strong>Chamadas ao modelo:</strong> {assistantRun.consumo?.chamadas_modelo ?? 0} · <strong>Ferramentas:</strong> {assistantRun.consumo?.chamadas_ferramentas ?? 0}</p>
                  {assistantRun.ciclo_id && (
                    <button type="button" className="go" onClick={() => onOpenCycle(assistantRun.ciclo_id)}>
                      Abrir ciclo {assistantRun.ciclo_id}
                    </button>
                  )}
                </div>
              </div>

              {!!assistantRun.ferramentas_executadas?.length && (
                <details className="excluded" open>
                  <summary>Ferramentas executadas ({assistantRun.ferramentas_executadas.length})</summary>
                  <ul>
                    {assistantRun.ferramentas_executadas.map((t, idx) => (
                      <li key={idx}><code>{t.ferramenta}</code> · {t.status} {t.erro ? `(${t.erro})` : ""}</li>
                    ))}
                  </ul>
                </details>
              )}

              {!!assistantRun.evidencias_consultadas?.length && (
                <details>
                  <summary>Evidências ({assistantRun.evidencias_consultadas.length})</summary>
                  <ul>{assistantRun.evidencias_consultadas.map((item, index) => (
                    <li key={index}>{item.origem} · {item.detalhe}</li>
                  ))}</ul>
                </details>
              )}

              {assistantResult?.inventario && (
                <details className="excluded" open>
                  <summary>Resultado do Agente de Estoque ({assistantResult.inventario.produtos_analisados} itens analisados)</summary>
                  <p>Rupturas: {assistantResult.inventario.produtos_em_ruptura?.length ?? 0} · Em risco: {assistantResult.inventario.produtos_em_risco?.length ?? 0} · Excesso: {assistantResult.inventario.produtos_com_excesso?.length ?? 0}</p>
                  <p>Valor estimado: {brlCents(assistantResult.inventario.valor_estimado_centavos)}</p>
                </details>
              )}

              {assistantResult?.compras?.pedidos_por_fornecedor?.length > 0 && (
                <details className="excluded" open>
                  <summary>Rascunhos de pedido por fornecedor ({assistantResult.compras.pedidos_por_fornecedor.length})</summary>
                  {assistantResult.compras.pedidos_por_fornecedor.map((p, idx) => (
                    <div key={idx} className="candidate">
                      <strong>{p.fornecedor_cnpj}</strong>
                      <span>Subtotal R$ {p.subtotal} · {p.itens?.length ?? 0} item(ns) · {p.status}</span>
                    </div>
                  ))}
                </details>
              )}

              {!!assistantRun.pendencias?.length && (
                <details className="excluded" open>
                  <summary>Pendências ({assistantRun.pendencias.length})</summary>
                  {assistantRun.pendencias.map((p, i) => (
                    <p key={i} className="warning">{p.tipo}: {p.motivo}</p>
                  ))}
                </details>
              )}

              {!!assistantResult?.proximas_acoes?.length && (
                <details className="excluded" open>
                  <summary>Próximas ações</summary>
                  <ul>
                    {assistantResult.proximas_acoes.map((a, i) => <li key={i}>{a}</li>)}
                  </ul>
                </details>
              )}
            </div>
          )}
        </article>
      )}

      {tab === "agentes" && (
        <>
          <div className="agents">
            {visibleAgents.map(agent => {
              const Icon = AGENT_ICONS[agent.id] || Bot;
              return (
                <article key={agent.id}>
                  <small>AGENTE ESPECIALIZADO · {agent.estado_atual.toUpperCase()}</small>
                  <h2><Icon size={18} /> {agent.nome}</h2>
                  <p>{agent.responsabilidade}</p>
                  <p><strong>Última execução:</strong> {agent.ultima_execucao ? `${agent.ultima_execucao.estado} (${agent.ultima_execucao.modo_provedor})` : "Nunca executado"}</p>
                  <p><strong>Pendências:</strong> {agent.pendencias_abertas}</p>
                  <p><strong>Fontes conectadas:</strong> {agent.fontes_conectadas.join(", ")}</p>
                  <p><strong>Ferramentas ({agent.ferramentas.length}):</strong> {agent.ferramentas.join(", ")}</p>
                  <p><strong>Restrições:</strong> envio externo {agent.permissoes?.permitir_envio_externo ? "sim" : "bloqueado"}, escrita ERP bloqueada, autoaprovação bloqueada.</p>
                  <button type="button" className="go" disabled={busy} onClick={() => runSingleAgent(agent.id)}>
                    <Play size={15} /> Executar {agent.nome}
                  </button>
                </article>
              );
            })}
          </div>

          <article>
            <small>AGENT OPERATING PROCEDURES · POLÍTICAS DA LOJA</small>
            <h2><SlidersHorizontal size={18} /> Configurar e simular política</h2>
            {policies?.vigentes?.[store] && (
              <p>
                <strong>Política vigente:</strong> v{policies.vigentes[store].versao} ({policies.vigentes[store].estado}) ·
                Cobertura {policies.vigentes[store].parametros.cobertura_desejada_dias}d ·
                Segurança {policies.vigentes[store].parametros.estoque_seguranca_dias}d ·
                Tolerância alta {policies.vigentes[store].parametros.tolerancia_aumento_bps / 100}%
              </p>
            )}
            <form onSubmit={simulatePolicy} className="assistant-form">
              <textarea
                rows={2}
                value={policyText}
                onChange={e => setPolicyText(e.target.value)}
                disabled={busy}
              />
              <button type="submit" disabled={busy}>Simular impacto da política</button>
            </form>

            {policyEval && (
              <div className="candidate">
                <div>
                  <strong>Interpretações:</strong> {policyEval.interpretacoes.join("; ") || "Nenhuma"}
                  {policyEval.ambiguidades.map((a, i) => <p key={i} className="warning">{a}</p>)}
                  <p><strong>Diferenças:</strong> {policyEval.simulacao_impacto.diferencas_parametros.length} parâmetro(s)</p>
                  {policyEval.simulacao_impacto.impacto_itens.map((it, i) => (
                    <p key={i}>Simulação {it.sku}: necessidade {it.necessidade_anterior} → {it.necessidade_proposta}</p>
                  ))}
                </div>
                {policyEval.rascunho && (
                  <div>
                    <label>
                      Aprovador responsável
                      <input value={approver} onChange={e => setApprover(e.target.value)} placeholder="Nome do gestor" />
                    </label>
                    <button type="button" className="go" onClick={() => publishPolicyDraft(policyEval.rascunho.id)}>
                      Confirmar e publicar v{policyEval.rascunho.versao}
                    </button>
                  </div>
                )}
              </div>
            )}
          </article>

          <article>
            <small>HISTÓRICO DE EXECUÇÕES</small>
            <h2>Execuções persistidas</h2>
            {!executions.length ? (
              <p>Sem execuções gravadas.</p>
            ) : (
              <div className="scroll">
                <table>
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Agente</th>
                      <th>Estado</th>
                      <th>Modo</th>
                      <th>Etapa</th>
                      <th>Ações</th>
                    </tr>
                  </thead>
                  <tbody>
                    {executions.map(ex => (
                      <tr key={ex.id}>
                        <td>{ex.id.slice(0, 8)}…</td>
                        <td>{ex.agente_id}</td>
                        <td>{ex.estado}</td>
                        <td>{ex.modo_provedor}</td>
                        <td>{ex.etapa_atual}</td>
                        <td>
                          <button type="button" onClick={() => openExecution(ex.id)}>Ver execução</button>
                          {["interrompida", "falhou", "aguardando_decisao"].includes(ex.estado) && (
                            <button type="button" onClick={() => controlExecution(ex.id, "retomar")}>Retomar</button>
                          )}
                          {["executando", "interrompida", "aguardando_decisao"].includes(ex.estado) && (
                            <button type="button" onClick={() => controlExecution(ex.id, "cancelar")}>Cancelar</button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </article>
        </>
      )}

      {tab === "decisoes" && (
        <article>
          <small>CENTRAL DE DECISÕES</small>
          <h2><AlertTriangle size={18} /> Exceções e aprovações pendentes</h2>
          {!decisions.length && !(overview?.pendencias?.length) ? (
            <p><CheckCircle2 size={15} /> Nenhuma pendência aberta para esta loja.</p>
          ) : (
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>Tipo</th>
                    <th>SKU / Fornecedor</th>
                    <th>Motivo</th>
                    <th>Ciclo</th>
                    <th>Decisão</th>
                  </tr>
                </thead>
                <tbody>
                  {decisions.map(d => (
                    <tr key={d.id}>
                      <td><strong>{d.tipo}</strong></td>
                      <td>{[d.sku, d.cnpj].filter(Boolean).join(" · ") || "—"}</td>
                      <td>{d.motivo}</td>
                      <td>{d.ciclo_id ? <button type="button" onClick={() => onOpenCycle(d.ciclo_id)}>Abrir ciclo</button> : "—"}</td>
                      <td>
                        <button type="button" disabled={busy} onClick={() => resolveDecision(d, "recusar")}>
                          Recusar oferta
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </article>
      )}
    </section>
  );
}
