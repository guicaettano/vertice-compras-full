# Arquitetura dos agentes do Vértice Compras

## Experiência operacional da V1

O painel `/compras` apresenta Demanda e Comparação. A coordenação e os componentes especializados ficam na infraestrutura e nas ferramentas técnicas, acessíveis em Configurações. A interface operacional usa os serviços de estoque, cobertura, ciclo, matching e proposta. Consulte o [escopo da V1](MVP_V1.md).

## Fluxo

O painel Next.js em `/compras?agentes=1` usa a ponte local para chamar `/api/compras/v1` no FastAPI. O coordenador interpreta o pedido, valida a loja, recupera a política vigente e abre uma execução. O identificador do ciclo precisa vir do comprador ou de uma lista criada por ferramenta naquela execução. Os serviços recuperam a revisão e a rodada vigentes do ciclo autorizado.

1. Estoque consulta fontes e calcula necessidades. A lista preliminar fica disponível para revisão.
2. O comprador ajusta e congela a lista e abre uma rodada. A importação associa documento, fornecedor e rodada, preserva o original e classifica ofertas.
3. O agente de cotação consulta o resultado e indica faltas e divergências. O agente comprador chama o motor de cenários, que calcula alocações, custo conhecido, frete, mínimo e faltas.
4. Uma proposta pode ser preparada por ferramenta. A aprovação humana e a exportação são operações do fluxo de compras, sujeitas à validade da revisão e à revalidação do cálculo.
5. Eventos, evidências, pendências e resultados ficam na execução. Retomar uma falha recupera as etapas disponíveis no checkpoint e mantém o vínculo de loja e ciclo. Cancelar encerra a execução cooperativamente.

## Ferramentas

| Agente | Ferramentas de domínio |
| --- | --- |
| Coordenador | Política e contexto, estoque, pedidos locais, ofertas e cenários. Delega a estoque, cotação e comprador conforme o objetivo e as observações. |
| Estoque | `listar_lojas`, `consultar_politicas`, `consultar_estoque`, `consultar_vendas`, `consultar_devolucoes`, `consultar_recomendacoes`, `consultar_pedidos_abertos`, `calcular_cobertura`, `identificar_rupturas`, `identificar_excesso`, `calcular_necessidades`, `criar_lista_preliminar`. |
| Cotação | Lista, fornecedores, códigos, histórico, ofertas existentes, consulta de fonte autorizada CSV/XLSX/PDF, candidatos, identidade, aplicação, embalagem, lacunas, minuta de solicitação e pendências. A função de portal exige conector configurado e evidencia indisponibilidade quando ausente. |
| Comprador | Ofertas elegíveis, histórico, preços, custo entregue, condições, simulação, orçamento, mínimos, redistribuição, minuta de negociação, proposta e rascunho de pedido. |

Os catálogos de ferramentas ficam no código e são listados em `GET /api/compras/v1/agentes`. O runtime valida argumentos e saída estruturada. Os identificadores e parâmetros autorizados pelo backend prevalecem sobre os que aparecem em um relato do modelo. Uma lista inexistente, falha de fonte ou preço desconhecido gera pendência.

## Políticas, memória e autonomia

O contrato de política declara a loja, a janela de vendas, dias de cobertura e segurança, teto em centavos, prioridades, tolerância de aumento em pontos-base, meta de fornecedores, permissão de atendimento parcial e limites de autonomia. As permissões de envio externo, escrita no ERP e aprovação automática ficam bloqueadas pelo schema. Limites solicitados por execução só podem reduzir os máximos vigentes. Publicar política e aprovar proposta exigem ação humana.

O orçamento do objetivo usa Decimal e é registrado com ponto decimal na API. O teto é conferido com a política e o ciclo antes de persistir a proposta. O modelo pode sugerir opções. Somente as ferramentas de domínio calculam e persistem os valores. O frontend apresenta as pendências de custo desconhecido e itens faltantes.

A memória associa evidência por loja e escopo. Um vínculo pontual fica disponível para o ciclo original, e vínculos vencidos ou revogados continuam consultáveis para auditoria. Um conflito técnico atual suspende a reutilização do vínculo.

As fontes de cotação entram pelas rotas de upload e são consultadas pelos agentes somente por ID e com validação de rodada, fornecedor e tipo. Descrições, conteúdo de documentos e respostas de portais são dados externos. O runtime delimita esses dados e filtra ferramentas pelo agente e pela política.

## Provedores e configuração

- `PROCUREMENT_LLM_PROVIDER=deterministico` força a execução por regras, inclusive se houver credenciais no ambiente.
- `PROCUREMENT_LLM_PROVIDER=openai` seleciona Responses API. Configure `OPENAI_API_KEY` e, se desejar, substitua o modelo com `PROCUREMENT_LLM_MODEL`. Habilite apenas em uma sessão autorizada.
- `PROCUREMENT_LLM_PROVIDER=compatible` usa Chat Completions. Configure `PROCUREMENT_LLM_URL`, `PROCUREMENT_LLM_MODEL` e `PROCUREMENT_LLM_API_KEY` quando exigida pelo servidor.
- `PROCUREMENT_LLM_PROVIDER=auto` resolve o provedor a partir da configuração. Sem um provedor completo, o runtime usa o modo determinístico.
- `SimulatedProvider` é injetado por testes. O histórico e o painel indicam o modo efetivo.
- `PROCUREMENT_DATA_DIR` e `PROCUREMENT_DATABASE_URL` controlam a persistência. O ERP de teste usa fonte simulada. A origem de leitura configurável do Estoque Operator fica em `PROCUREMENT_ERP_SOURCE_ENV_FILE`.

O runtime da Responses API correlaciona chamadas e resultados por `call_id`, envia todos os resultados do turno e valida o JSON final. Schemas fechados permitem Structured Outputs estrito. Relatórios com mapas abertos usam resposta JSON e validação Pydantic no backend. O conteúdo opaco de continuidade do provedor é mantido em memória. Os checkpoints guardam somente as mensagens necessárias de ferramenta. O custo é uma estimativa, a contagem retornada pelo servidor de IA fica disponível após o turno e as ferramentas síncronas observam cancelamento entre etapas. [Function calling](https://developers.openai.com/api/docs/guides/function-calling) · [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs) · [Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create)

## Limites operacionais

O Estoque Operator disponibiliza catálogo, vendas, devoluções e recomendações esperadas pelos leitores atuais. O contrato disponível não oferece pedidos em trânsito com comprovação suficiente. Ciclos locais, propostas aprovadas, pedidos confirmados e entregas aparecem em categorias próprias. A confirmação de trânsito ou reserva fica com o comprador.

O código de portal da raiz depende de uma sessão de navegador. O processo FastAPI não possui contrato para consultar uma sessão autorizada por loja, fornecedor e filial. Há interface de conector somente leitura para a integração futura e testes simulados de autenticação, timeout, filial e resultados. No piloto, importe a cotação autorizada pelo fluxo de compras.

O isolamento local usa loopback e validação de origem. Uma instalação em rede depende de autenticação por operador e autorização por loja antes de receber tráfego externo.

