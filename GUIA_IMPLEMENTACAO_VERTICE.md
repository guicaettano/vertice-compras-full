# Vértice Compras | Guia de implementação

**Versão 1.0 · 13 de dezembro de 2026 · Proposta técnica para validação pelo Product Owner**

O Vértice prepara compras de reposição para lojas de autopeças e motopeças. Lê a operação da loja, calcula o que falta, reúne ofertas, verifica as peças e entrega pedidos separados por fornecedor para aprovação humana. O comprador consegue seguir cada quantidade e cada preço até a origem.

**Primeira entrega recomendada.** Fazer uma compra de uma loja atravessar o sistema inteiro com três produtos e duas tabelas de preços. Fechar o navegador, reabrir a compra, corrigir uma pendência e exportar a versão aprovada. Só então ampliar as fontes, a autonomia e o volume.

Este documento descreve o trabalho futuro. Os caminhos vinculados apontam para código existente na data da análise. Nomes de tabelas, contratos, regras e telas identificados como propostos são decisões de projeto a validar. Exemplos numéricos são fictícios. Este guia não autoriza edição de dados de referência, envio a fornecedores, emissão no ERP, merge ou deploy.

## Índice

1. [Objetivo, limites e referências](#escopo)
2. [Inventário técnico e compatibilidade](#inventario)
3. [A jornada de compra](#jornada)
4. [Arquitetura e contratos dos agentes](#agentes)
5. [Políticas, autonomia e memória](#politicas)
6. [Estoque, demanda e reposição](#demanda)
7. [Lista, orçamento e compras em aberto](#lista)
8. [Rodadas e aquisição de ofertas](#cotacao)
9. [Identidade, alternativas e comparabilidade](#pecas)
10. [Custo total, cenários e negociação](#cenarios)
11. [Decisões, aprovação e exportação](#decisoes)
12. [Persistência e migrações](#dados)
13. [API e coordenação resiliente](#api)
14. [Experiência no Next.js](#interface)
15. [Segurança, IA e operação](#operacao)
16. [Backlog em ordem de execução](#backlog)
17. [Testes, métricas e piloto](#validacao)
18. [Decisões do produto e entrega ao revisor](#entrega)

<a id="escopo"></a>
## 1. Objetivo, limites e referências

### 1.1 Resultado para o comprador

| Pergunta ao abrir o sistema | Resposta mínima verificável |
|---|---|
| O que pode faltar nesta loja? | SKU, saldo disponível, giro, prazo, cobertura, risco e data da leitura |
| Quanto preciso pedir? | Memória do cálculo, entradas consideradas, regra usada e ajuste humano |
| Quais ofertas correspondem à minha peça? | SKU interno e externo, referência, posição, unidade, embalagem e prova |
| Onde vale comprar? | Quantidade atendida, preço normalizado, custo do pedido, prazo e pendências |
| O que preciso decidir agora? | Exceções com impacto, opções e consequência de cada opção |
| O que está pronto para pedir? | Versão aprovada, arquivos por fornecedor e lista separada de faltas |

**Lojas iniciais.** R&R Motos usa CCI e a chave de rota `rr-motos`. R&R Autopeças usa TagPlus e `rr-autopecas`. Confirmar o vínculo único da loja e do provedor no Estoque Operator antes da consulta. Cada ciclo pertence a uma loja. O mesmo SKU pode ter significados distintos nas duas operações.

**Fronteiras.** O Estoque Operator fornece os dados sincronizados disponíveis. CCI e TagPlus continuam como sistemas operacionais. O Vértice guarda a análise, as versões da lista, as evidências das ofertas, as decisões e os rascunhos de pedido. No piloto, a conexão com o ERP é de leitura. Exportar um arquivo não significa enviar, confirmar ou receber um pedido.

### 1.2 O que aproveitar das referências

| Referência pública | Princípio observado | Decisão para o Vértice |
|---|---|---|
| [Didero · Planejamento e reposição](https://www.didero.ai/agentic-systems/planning-replenishment) | Partir de estoque, pedidos abertos, prazos e políticas | Mostrar quantidades e datas das entradas usadas na sugestão |
| [Didero · Cotação](https://www.didero.ai/agentic-systems/sourcing-quoting) | Estruturar necessidades e respostas em uma rodada | Uma linha de necessidade pode receber várias ofertas rastreáveis |
| [Didero · Footprint](https://www.didero.ai/case-studies/footprint) e [FABco](https://www.didero.ai/case-studies/fabco) | Integrar planejamento e compras, encaminhar divergências | Uma fila de decisões ligada à compra original |
| [Didero · Coordenação](https://www.didero.ai/blog/we-should-build-our-own-ai-agents) | Compartilhar contexto e evitar ações conflitantes | Um coordenador, uma versão vigente e controle de concorrência |
| [Lio · Sistema multiagente](https://www.lio.ai/product/multi-agent-system) | Compartilhar histórico entre funções especializadas | Memória estruturada por loja, peça e fornecedor |
| [Lio · Supervisão](https://www.lio.ai/newsroom/from-operational-buyer-to-agent-supervisor-the-procurement-workforce-of-the-future) e [PR to PO](https://www.lio.ai/product/pr-to-po) | Transformar procedimentos em verificações operacionais | Políticas versionadas com alertas, bloqueios e ações |
| [Lio · Compras recorrentes](https://www.lio.ai/product/tailspend-savings) e [compras estratégicas](https://www.lio.ai/product/strategic-procurement) | Usar histórico, ampliar concorrência e comparar distribuições | Sugerir nova cotação e simular cenários com custo entregue |
| [Lio · BASF Coatings](https://www.lio.ai/customers/basf-coatings) | Unificar a entrada e reduzir duplicidade de materiais | Começar em uma única compra e reaproveitar vínculos confirmados |

São descrições dos próprios fornecedores. Não há inferência sobre modelos proprietários, uma obrigação de reproduzir sua arquitetura ou metas de economia importadas dos estudos de caso.

### 1.3 Limites de escopo

- **Piloto assistido.** Loja selecionada, execução manual, dados sincronizados ou arquivo, lista editável, ofertas importadas, conferência, comparação por custo conhecido, aprovação e exportação. Começar com BRL e quantidades inteiras em unidades explicitamente suportadas.
- **V1 completa.** Janelas de giro, políticas por loja, prazos, entradas confirmadas, memória de vínculos, PDF integrado, múltiplos cenários, tarefas recorrentes de leitura, histórico e rascunhos de negociação.
- **Expansão condicionada.** Consulta autorizada a portais, fornecedores adicionais, mensageria, gravação no ERP, previsão estatística e compras conjuntas entre lojas exigem avaliação própria. O primeiro conector candidato é Real Duas Rodas.
- **Adiar.** Contas a pagar, contratos, logística completa, CRM, editor genérico de agentes, novo frontend comercial e microsserviços. Preservar as funcionalidades já existentes durante a migração.

<a id="inventario"></a>
## 2. Inventário técnico e compatibilidade

A raiz contém o Next.js e scripts Python próprios. Nos caminhos de backend abaixo, a base é [procurement-intelligence/](procurement-intelligence/). Ler [AGENTS.md](AGENTS.md), [README da raiz](README.md) e [README da API](procurement-intelligence/README.md) antes de modificar o fluxo.

| Ponto de partida existente | Uso na implantação |
|---|---|
| [Tela de compras](app/compras/page.js) e [estilos](app/compras/compras.css) | Manter como entrada. Separar formulário, grade, evidências, cenários e exportação conforme cresçam |
| [Ponte ERP do Next](app/api/estoque/erp/%5B...path%5D/route.js) e [ponte de reposição](app/api/estoque/reposicao/route.js) | Preservar validação de origem, lista de caminhos, limites, ausência de cache e tratamento de indisponibilidade |
| [FastAPI](procurement-intelligence/app/main.py) e [dependências de acesso](procurement-intelligence/app/api/dependencies.py) | Registrar rotas adicionais via fábrica. Manter a restrição local do piloto |
| [Rotas de estoque](procurement-intelligence/app/api/stock_replenishment_routes.py), [catálogo ERP](procurement-intelligence/app/catalog/stock_erp.py) e [vendas](procurement-intelligence/app/catalog/monthly_erp.py) | Reutilizar vínculos, validação, leitura e proveniência. Confirmar campos realmente disponíveis para trânsito e reservas |
| [Agente mensal](procurement-intelligence/app/pricing/monthly_agent.py) | Preservar cálculo mensal e criar modo de cobertura separado |
| [Reposição por estoque](procurement-intelligence/app/pricing/stock_replenishment.py) e [matching de estoque](procurement-intelligence/app/pricing/stock_matching.py) | Extrair funções reutilizáveis da leitura de arquivos, avaliação de ofertas e alocação |
| [Compra rápida](procurement-intelligence/app/pricing/quick_purchase.py), [reposições](procurement-intelligence/app/replenishment.py) e [rodadas](procurement-intelligence/app/quotation_rounds.py) | Manter os fluxos legados e adaptar as novas linhas estruturadas |
| [Regras de identidade](procurement-intelligence/app/matching/), [ingestão](procurement-intelligence/app/ingestion/) e [normalização](procurement-intelligence/app/normalization/) | Reusar leitores e bloqueios. Validar que PDF e tabela chegam à mesma política de decisão |
| [Entidades](procurement-intelligence/app/models/entities.py) e [Alembic](procurement-intelligence/migrations/) | Estender histórico sem reescrever eventos, propostas, fontes e decisões antigas |
| [Painel anterior](app/painel/page.js), [agente de portal](agente.py), [cotação web](cotacao_web.py) e [revisão IA](revisao_ia.py) | Integrar por adaptadores após validar entradas, saídas e efeitos. Manter acesso às cotações antigas |

### 2.1 Quatro diferenças que precisam de testes antes da união

1. **Formato da lista.** A requisição de estoque conhece SKU, unidade, saldo e alvo. O caminho textual `load_demand` lê quantidade seguida de descrição e extrai atributos assumindo `UN`. A lista estruturada deve ser a fonte das compras novas. Nunca reconstruir a identidade lendo a descrição de uma exportação.
2. **Quantidade.** `RequisitionLine.quantity` hoje deriva de alvo menos saldo. Uma quantidade decidida pelo comprador ou já abatida de entradas deve viajar como campo próprio. Recalcular pelo caminho antigo pode desfazer o ajuste ou duplicar a dedução.
3. **Fornecedor.** Tabelas do planejador podem chegar com nome livre. Rodadas persistentes usam CNPJ cadastrado, validação de emissor e controle de versão. Exigir associação explícita para consolidar e aprovar. Não inventar CNPJ a partir de nome.
4. **Caminhos de decisão.** O planejador por arquivo classifica e aloca as ofertas automáticas por preço e saldo. A rodada PDF prepara outra representação de proposta. Criar testes equivalentes para os dois caminhos antes de compartilhar decisões. Uma proposta antiga conserva o resultado original.

<a id="jornada"></a>
## 3. A jornada de compra

```mermaid
flowchart TD
    A[Escolher loja e política] --> B[Capturar estoque e vendas]
    B --> C[Calcular necessidades e mostrar evidências]
    C --> D[Revisar lista e congelar versão]
    D --> E[Selecionar fornecedores e abrir rodada]
    E --> F[Importar e conferir ofertas]
    F --> G{Há oferta elegível?}
    G -->|Sim| H[Simular pedidos]
    G -->|Não| I[Explicar falta ou solicitar revisão]
    I -->|Nova evidência| F
    I -->|Adiar item| H
    H --> J[Revalidar dados e aprovar proposta]
    J --> K[Exportar pedidos e relatório de faltas]
```

### 3.1 O que identifica uma compra

Um `ciclo_id` acompanha a compra desde a análise. A versão congelada da lista gera uma reposição persistida. O comprador pode voltar à lista antes de aprovar. Uma correção após a abertura da rodada gera nova revisão, preserva a rodada anterior e invalida os resultados afetados. A interface sempre mostra qual versão está em análise.

| Situação proposta do ciclo | Ação para avançar | Condição de saída |
|---|---|---|
| Em análise | Capturar dados, aplicar política | Existe leitura válida ou falha identificada |
| Lista em revisão | Ajustar, remover, incluir e justificar | Há ao menos uma linha elegível e o comprador libera a lista |
| Sem necessidade | Encerrar com memória da análise | Nenhum item positivo e nenhuma falta de dados confundida com demanda zero |
| Em cotação | Coletar ofertas, classificar linhas | Respostas concluídas ou encerramento explícito com motivo |
| Proposta pronta | Conferir cenários e selecionar um | Custos e restrições revalidados, faltas explicitadas |
| Aprovada | Exportar a versão assinada | Arquivos vinculados à aprovação, com histórico de geração |
| Cancelada ou substituída | Preservar histórico | Encerrar trabalhos pendentes e impedir exportação operacional |

**Separar os estados.** Para reposições vinculadas, derivar a situação após congelamento dos estados existentes `recebida`, `em_cotacao`, `proposta_pronta`, `aprovada`, `confirmada` e `entregue`. Respeitar `TRANSITIONS` de [replenishment.py](procurement-intelligence/app/replenishment.py). Não criar uma segunda máquina capaz de aprovar a mesma compra. Uma exceção de linha não paralisa as demais. Falhas de execução ficam no registro da tarefa, preservando o último estado comercial válido.

<a id="agentes"></a>
## 4. Arquitetura e contratos dos agentes

### 4.1 Organização recomendada

Manter Next.js, FastAPI, SQLAlchemy e Alembic. Usar o banco da aplicação para persistir trabalho e decisões. Manter a consulta ao Supabase do Estoque Operator no servidor. Começar com funções Python diretamente testáveis e um coordenador no mesmo processo para operações curtas. Introduzir um executor persistente antes de agendar consultas ou processar lotes longos.

| Agente visível | Função interna | Entrada principal | Entrega e condição de parada |
|---|---|---|---|
| Estoque | Analista de demanda | Loja, instante de corte, vendas, estoque e entradas | Necessidades com evidências ou lista de dados faltantes |
| Estoque | Planejador | Necessidades, orçamento e regras | Lista editável com prioridades. Aguarda liberação humana |
| Cotação | Coletor | Lista congelada e fornecedores | Ofertas originais e normalizadas, recusas e respostas ausentes |
| Cotação | Especialista em peças | Linhas, catálogo, ofertas e decisões anteriores | Decisão técnica e comercial por par, com motivos e incertezas |
| Comprador | Analista comercial | Pares elegíveis, custos, prazos e política | Cenários, pendências, rascunhos e pedidos para aprovação |

**Coordenador.** Seleciona a próxima tarefa permitida, verifica pré-condições e versões, evita duplicidade e registra resultado ou erro recuperável. Não troca uma decisão humana por uma recomendação automática. Os agentes não precisam conversar por texto. Leem registros identificados e escrevem resultados tipados.

### 4.2 Estrutura alvo dentro de `procurement-intelligence/app/`

```text
agents/
  demand.py             coordena consultas e valida suficiência dos dados
  planning.py           monta a lista usando regras de domínio
  sourcing.py           coordena respostas e documentos
  product_identity.py   delega a decisão técnica ao motor existente
  commercial.py         coordena cenários e recomendações
workflows/
  purchase_cycle.py     transições e pré-condições
  execution.py          trabalho persistido, retomada e idempotência
  exceptions.py         fila de decisões e invalidação
policies/
  schema.py             tipos, parâmetros e limites aceitos
  evaluation.py         precedência, efeito e evidências
pricing/
  demand_coverage.py    cálculo por cobertura
  scenarios.py          alocação e custo total
memory/
  links.py              projeção de vínculos vigentes
  history.py            referências de preço e decisões anteriores
integrations/
  suppliers/            adaptadores autorizados
api/
  purchase_cycle_routes.py
```

Criar arquivos à medida que receberem comportamento. Manter leitura do ERP em `catalog/` e extração em `ingestion/`. Não copiar algoritmos de matching para dentro dos agentes. Evitar dependência circular entre rotas e domínio. Duas rotas que fazem a mesma ação chamam o mesmo serviço transacional.

### 4.3 Contrato de uma execução

Cada tarefa recebe identificadores e versões. Os registros apontados são imutáveis enquanto a execução estiver em curso. Exemplo proposto com IDs ilustrativos.

```json
{
  "execucao_id": "run-104",
  "ciclo_id": "ciclo-27",
  "loja_id": "rr-motos",
  "etapa": "calcular_demanda",
  "versao_esperada": 3,
  "politica_id": "rr-motos-v4",
  "leitura_id": "leitura-802",
  "instante_corte": "2026-12-13T07:00:00-03:00",
  "gatilho": "manual",
  "versao_algoritmo": "cobertura-v1"
}
```

A resposta inclui estado, referências de saída, quantidades processadas, avisos, bloqueios e duração. Distinguir `concluida`, `parcial`, `aguardando_decisao`, `falha_recuperavel`, `falha_definitiva` e `substituida`. Uma execução concluída pode conter zero necessidades. Uma execução incompleta nunca produz o mesmo resumo de uma loja sem faltas.

<a id="politicas"></a>
## 5. Políticas, autonomia e memória

### 5.1 Procedimento operacional por loja

O comprador pode descrever uma preferência em português. A política executável é uma versão estruturada, validada, simulada e publicada por quem tem permissão. A IA pode rascunhar as regras. Uma instrução ambígua fica pendente.

Exemplo de política de teste. Preços em centavos de real, percentuais em pontos-base, prazos em dias corridos. Os números não estão aprovados para uso real.

```json
{
  "loja_id": "rr-motos",
  "versao": 4,
  "modo": "cobertura",
  "janelas_dias": [30, 60, 90],
  "janela_base_dias": 30,
  "prazo_padrao_dias": 5,
  "cobertura_apos_entrega_dias": 30,
  "seguranca_dias": 7,
  "idade_maxima_saldo_horas": 48,
  "orcamento_centavos": 2000000,
  "meta_fornecedores_por_item": 3,
  "alerta_aumento_bps": 1000,
  "revisar_excesso_embalagem": true,
  "aceitar_troca_marca_automatica": false,
  "permitir_envio_externo": false,
  "permitir_escrita_erp": false
}
```

| Tipo de regra | Exemplo | Consequência |
|---|---|---|
| Bloqueio de integridade | Loja divergente, unidade desconhecida, posição incompatível | Impedir a ação afetada até correção da evidência |
| Bloqueio comercial | Orçamento excedido ou mínimo obrigatório descumprido | Recalcular a proposta ou solicitar alteração autorizada da condição |
| Revisão | Aumento superior ao limite, lote acima da necessidade | Abrir decisão com alternativas e impacto |
| Alerta | Menos propostas que a meta | Informar lacuna e sugerir nova consulta |
| Ação interna | Nova leitura válida após sincronização | Preparar nova análise quando a automação estiver ativa |

**Ordem de aplicação.** Restrições de segurança e identidade são invariantes. Para parâmetros configuráveis, usar regra do SKU, depois categoria, loja e padrão explícito. A restrição mais forte prevalece quando duas permissões entram em conflito. Rejeitar configurações contraditórias de mesma prioridade. Gravar parâmetro efetivo e origem por linha.

**Ciclo da política.** Rascunho → validação de tipos e limites → simulação em dados históricos congelados → comparação com política vigente → publicação humana → nova versão. Mostrar itens incluídos, retirados, diferenças de caixa e novas pendências. Reverter criando versão equivalente à anterior. Ciclos abertos mantêm a versão original até recálculo explícito.

### 5.2 Autoridade e limites

| Operação | Agente no piloto | Comprador | Gestor autorizado |
|---|---|---|---|
| Ler dados e preparar lista | Executa se solicitado | Aciona e revisa | Define escopo |
| Ajustar quantidade decidida | Sugere | Decide e justifica | Revisa |
| Selecionar fornecedores | Sugere cadastrados | Confirma | Configura preferências |
| Confirmar nova equivalência | Apresenta evidências | Decide dentro do escopo | Valida exceções permitidas |
| Publicar política ou ampliar orçamento | Simula | Solicita | Autoriza e registra |
| Aprovar proposta e liberar pedido | Prepara | Aprova dentro da alçada | Decide acima da alçada |
| Enviar mensagem ou emitir pedido no ERP | Desabilitado | Fora do sistema no piloto | Depende de novo escopo |

No piloto local, o nome informado em um formulário é identificação declarada. Não tratá-lo como autenticação forte. Antes do uso compartilhado, implementar identidade verificável, papéis e isolamento de lojas no servidor.

### 5.3 Como guardar decisões sem perpetuar erros

- **Vínculo técnico.** Registrar loja, produto interno, fornecedor, código externo, fabricante, referência, versão dos atributos críticos, evidência, resultado, autor, validade e motivo.
- **Decisão pontual.** Aceitar uma alternativa em uma compra vale apenas para aquela linha e revisão. Reuso futuro exige ação separada, elegível e rastreável.
- **Rejeição.** Reapresentar somente quando a especificação ou evidência mudar. Guardar o motivo da rejeição anterior junto da nova comparação.
- **Preço.** Distinguir ofertado, aprovado, efetivamente comprado e recebido. Não inferir compra realizada pela exportação. Guardar unidade, embalagem, condições e validade.
- **Invalidar o reuso** se marca, código, embalagem, quantidade, posição ou demais atributos críticos mudarem. Suspender vínculos contraditórios até revisão. Toda revogação gera evento.
- **Proteção da referência.** Decisões de uso não alteram gabaritos, dicionários globais, modelos treinados ou dados canônicos de referência sem autorização própria.

<a id="demanda"></a>
## 6. Estoque, demanda e reposição

### 6.1 Captura reprodutível

1. Resolver loja e provedor. Exigir correspondência única. Descartar respostas de outra loja e registrar o erro.
2. Fixar um instante de corte e o fuso `America/Bahia`. Persistir instantes em UTC e mostrar datas locais. Usar intervalo com início inclusivo e fim exclusivo.
3. Ler catálogo, saldos e movimentos em páginas estáveis, registrar identificadores, horário de sincronização, filtros e totais por fonte. Não declarar leitura completa se faltar página.
4. Verificar se saldo é físico ou já desconta reservas. Deduzir reservas só quando estiverem incluídas no físico. Não combinar saldo calculado por duas fontes.
5. Levantar quais campos de pedidos abertos, reservas, ruptura e prazos estão realmente disponíveis. Fontes ausentes são desconhecidas. Não assumir zero, inventar coluna ou pedir credenciais pelo chat.
6. Deduplicar pela identidade do movimento na origem. Se não houver chave segura, abrir pendência em vez de colapsar vendas apenas por data e quantidade.
7. Registrar leitura normalizada, procedência por item, totais e resumo criptográfico. Comparar começo e fim da sincronização. Em caso de mudança durante a captura, repetir com corte consistente ou sinalizar leitura parcial.

### 6.2 Modos de cálculo

| Modo | Comportamento |
|---|---|
| Recomendações do Estoque Operator | Carregar sugestões positivas validadas. Registrar que o cálculo vem da origem e quais componentes já foram descontados |
| Mês, compatibilidade | Preservar o resultado atual de vendas líquidas do mês menos saldo atual, limitado a zero |
| Arquivo de estoque | Preservar saldo e alvo informados no arquivo e a origem de cada linha |
| Cobertura, novo | Calcular taxa de consumo e necessidade projetada segundo uma política versionada |

Escolher um único modo por cálculo. Se o comprador quiser comparar dois modos, produzir duas simulações identificadas. Nunca somar recomendações da mesma necessidade.

No modo mensal existente, meses anteriores também usam saldo atual. O mês em curso termina no instante de consulta. Devoluções conhecidas de vendas originadas no período podem alterar o resultado. Preservar avisos existentes, inclusive o de saldo com data ausente ou anterior a 48 horas. Um bloqueio mais estrito exige política explícita no fluxo novo.

### 6.3 Cálculo de cobertura proposto

1. Para o primeiro algoritmo, usar os últimos 30 dias completos da loja como janela base. Apresentar 60 e 90 dias para contexto e tendência. Evitar somar janelas sobrepostas. A política pode selecionar outra janela.
2. Consolidar vendas efetivas e devoluções vinculadas, excluindo cancelamentos conforme a semântica da origem. Sinal ambíguo, vendas líquidas negativas ou conversão de unidade incerta geram revisão.
3. Se houver série diária confiável de disponibilidade, calcular a taxa sobre dias observáveis com estoque e vendas atribuíveis ao período observado. Exibir contagem de dias. Períodos com poucos dias disponíveis exigem revisão.
4. Sem histórico de disponibilidade, usar dias da janela completa e expor a limitação. Uma possível ruptura prolongada exige avaliação. Produto novo sem histórico não recebe consumo inventado.
5. Separar risco imediato de ruptura da quantidade necessária para atingir o horizonte. Uma entrada pode ajudar o saldo final e chegar tarde demais para evitar a falta.

```text
taxa = vendas_líquidas_observadas / dias_observados
disponível = saldo_físico − reservas_ainda_não_descontadas
horizonte = prazo_até_entrega + cobertura_após_entrega
alvo = teto(taxa × (horizonte + dias_de_segurança))
entrada_elegível = soma dos saldos confirmados que chegam até o horizonte
necessidade = máximo(0, alvo − disponível − entrada_elegível)
cobertura_atual = disponível / taxa, se taxa > 0
```

Usar aritmética decimal e arredondar o alvo uma única vez. Prazo até entrega inclui o tempo necessário para liberar o pedido. Se a cobertura configurada já inclui o prazo, converter a política explicitamente antes do cálculo. Saldo negativo exige interpretação da origem. Taxa zero válida produz cobertura sem estimativa numérica, sem divisão por zero.

**Projeção diária.** Para cada data até o horizonte, somar entregas previstas e subtrair o consumo projetado. Declarar a convenção de recebimento no início do dia e consumo ao longo do dia. Se houver dia com saldo projetado negativo antes do primeiro recebimento viável, indicar data e quantidade em risco. Sugerir entrega antecipada, parcial ou alternativa autorizada. Não duplicar automaticamente essa quantidade no pedido regular.

### 6.4 Exemplo calculado

Uma peça vendeu 60 unidades líquidas em 30 dias observáveis. Há 14 unidades físicas e 2 reservadas ainda não descontadas. Existe uma entrada confirmada de 10 no dia 4. A política usa prazo de 5 dias, cobertura posterior de 20 e segurança de 3.

| Etapa | Resultado |
|---|---|
| Consumo | 60 ÷ 30 = 2 unidades/dia |
| Saldo disponível | 14 − 2 = 12 |
| Cobertura atual | 12 ÷ 2 = 6 dias |
| Alvo | 2 × (5 + 20 + 3) = 56 |
| Necessidade | 56 − 12 − 10 = **34 unidades** |
| Oferta somente em caixas de 6 | 6 caixas = 36 unidades, excedente de 2 para revisão |

Se a entrada mudar para o dia 28, ela fica depois do horizonte de 25 dias. A sugestão passa a 44 unidades, com aviso sobre possível excesso quando a entrega tardia chegar. Se o prazo do fornecedor escolhido mudar, reavaliar o risco e propor revisão da quantidade antes de fechar o cenário.

### 6.5 Comportamento em falhas

| Condição | Resultado esperado |
|---|---|
| Unidade ausente ou venda em unidade divergente | Bloquear linha e mostrar a fonte a corrigir |
| Mesmo SKU e unidade em dois cadastros da loja | Solicitar identificação do produto externo correto |
| Dados de trânsito indisponíveis | Marcar cálculo provisório e solicitar conferência de pedidos abertos |
| Pedido parcialmente recebido | Deduzir somente saldo a receber, sem incluir o que já entrou no estoque |
| Fonte fora do ar | Manter última leitura rotulada, oferecer nova tentativa ou importação manual |
| Falha em uma das lojas | Isolar execuções e manter disponível a loja válida |
| Mesma peça sem vendas e sem histórico de disponibilidade | Separar falta de informação de produto comprovadamente sem giro |

<a id="lista"></a>
## 7. Lista, orçamento e compras em aberto

### 7.1 Contrato mínimo de linha

```json
{
  "linha_id": "linha-044",
  "produto_origem_id": "catalogo-1821",
  "sku": "000471",
  "descricao_original": "FILTRO MODELO X",
  "unidade_base": "UN",
  "saldo_disponivel": 12,
  "alvo": 56,
  "entrada_elegivel": 10,
  "quantidade_sugerida": 34,
  "quantidade_decidida": 34,
  "quantidade_alocada": 0,
  "quantidade_excedente": 0,
  "custo_referencia_centavos": 1100,
  "prioridade": "alta",
  "evidencias": ["saldo-12", "vendas-60", "pedido-aberto-81"]
}
```

Tratar SKU como texto para manter zeros iniciais. Separar sugestão, decisão e quantidade efetivamente oferecida. Toda mudança registra autor, horário, valor anterior, novo valor e motivo. Remoção mantém a linha no histórico. Uma inclusão manual exige loja, produto ou descrição identificável, unidade, quantidade e justificativa.

### 7.2 Prioridade e limite de caixa

1. Classificar risco de ruptura antes da entrega, itens abaixo da segurança, recomposição normal e oportunidades opcionais. Exibir os critérios, incluindo a data estimada de falta.
2. Dentro da mesma faixa, ordenar por data de falta, importância definida pela loja e identificador estável. Evitar que itens com descrição mais parecida ganhem prioridade comercial.
3. Estimar o gasto com custo de referência válido. Mostrar o subtotal conhecido e a contagem sem preço. Ausência de custo não equivale a item gratuito.
4. Se o limite não cobrir todas as linhas, produzir lista priorizada e lista adiada com motivo. Permitir atendimento parcial quando a unidade e a política autorizarem. O primeiro algoritmo é uma heurística, sem garantia de ótimo global.
5. Reavaliar com preços e fretes reais depois da cotação. Nunca retirar uma linha crítica silenciosamente para caber no orçamento.
6. Antes de congelar, localizar outras listas ativas e pedidos da mesma loja e produto. Diferenciar rascunho, proposta aprovada, pedido confirmado e recebido. Alertar sobre sobreposição. Só uma entrada confirmada, no prazo e ainda não recebida pode ser descontada automaticamente.

**Saída.** Gravar revisão imutável com todas as linhas, totais e política. Criar a reposição vinculada uma vez. Permitir recuperar a lista mesmo que o ERP esteja indisponível depois. Uma revisão nova invalida a alocação anterior e pede reconciliação das respostas já recebidas.

<a id="cotacao"></a>
## 8. Rodadas e aquisição de ofertas

### 8.1 Fluxo operacional

1. Selecionar fornecedores cadastrados a partir da categoria, compras anteriores, códigos conhecidos e preferências. Mostrar por que cada um foi sugerido. Permitir edição.
2. Criar rodada com lista congelada, CNPJs validados, condições de entrega e pagamento e prazo futuro com fuso. Respeitar a regra atual de uma rodada aberta por reposição.
3. Gerar rascunhos individuais contendo somente a demanda pertinente, quantidade, unidade, especificação, destino e prazo. Não divulgar custos internos, orçamento ou ofertas de concorrentes.
4. Distinguir solicitação preparada, envio registrado pelo comprador, resposta parcial, resposta completa, sem oferta, recusa e ausência de resposta. Um rascunho não inicia contagem como envio confirmado.
5. Receber respostas e preservar o conteúdo original. Vincular fornecedor, rodada, revisão da lista, arquivo e versão do leitor. Uma correção substitui a versão ativa e preserva o original.
6. Exibir cobertura por item e fornecedor. Quando só há uma oferta elegível, sugerir novos fornecedores sem bloquear automaticamente urgências.
7. Encerrar por ação explícita do comprador. Registrar ausências e motivo. Se não houver ofertas elegíveis, entregar lista de faltas e opção de nova rodada.

### 8.2 Contratos por canal

| Canal | Entrada e prova | Tratamento inicial |
|---|---|---|
| CSV/XLSX | Arquivo, aba, linha, cabeçalhos, valor bruto e fornecedor selecionado | Validar colunas, quantidade, separador decimal, unidade e limites existentes |
| PDF | Documento, página, trecho, emissor, totais e termos | Reusar extração, conferir vínculo com fornecedor e bloquear divergência de emissor |
| Portal autorizado | Fornecedor, URL, instante, filial, código da oferta e evidência da tela | Respeitar sessão do comprador. Saldo incerto ou consulta incompleta gera revisão |
| Cotação digitada | Identificação do responsável, data e evidência anexada | Aceitar somente com trilha de origem e política aplicável |
| E-mail, WhatsApp ou API | Futuro conector com autorização, escopo e identificador externo | Começar por importação assistida. Exigir controle de envio e deduplicação antes de automatizar |

A consulta atual à Real Duas Rodas tem restrições documentadas no [README](README.md), incluindo sessão, resultados disponíveis e disponibilidade por filial. Não apresentar a primeira página como universo completo. Se o portal exigir autenticação, deixar a tarefa pendente e manter o restante do trabalho salvo.

### 8.3 Modelo normalizado de oferta

| Grupo | Campos indispensáveis para a decisão |
|---|---|
| Origem | ID da fonte, hash, localizador da linha, instante, validade, moeda, fornecedor e filial |
| Peça | Código externo, descrição original, marca, referência, atributos técnicos e aplicações |
| Forma de venda | Unidade ofertada, conteúdo por embalagem, preço por unidade ou pacote, lote mínimo e múltiplo |
| Comercial | Preço bruto, descontos aplicáveis, tributos adicionais, frete e sua regra, pagamento e prazo |
| Estoque | Quantidade disponível, unidade do saldo, confiabilidade, instante da leitura e limites |
| Processamento | Versão do extrator, avisos, associação à linha, estado e evidências de correspondência |

Nunca preencher conteúdo de embalagem como 1 apenas porque a descrição omitiu o pacote. Distinguir preço por caixa de preço por peça. Não somar novamente tributos já incluídos. Se uma condição crítica for desconhecida, informar subtotal provisório e bloquear a alegação de melhor custo final.

**Duplicidade.** Usar hash de conteúdo para detectar reenvio do mesmo arquivo na mesma rodada e fornecedor. Separar arquivos iguais em contextos diferentes. Impedir que a mesma oferta importada por dois canais duplique o saldo disponível. Se a identidade do estoque compartilhado for duvidosa, exigir revisão.

<a id="pecas"></a>
## 9. Identidade, alternativas e comparabilidade

### 9.1 Decisão em três perguntas

| Pergunta | Sinais principais | Resultado persistido |
|---|---|---|
| É a mesma peça? | Identificador forte no contexto correto, fabricante, referência, família, especificações e conflitos | Mesma, distinta ou indeterminada |
| Pode atender à mesma aplicação? | Aplicação, ano, posição, configuração e autorização de substituição | Alternativa possível, incompatível ou sem evidência |
| A oferta pode atender à demanda? | Unidade, embalagem, composição, saldo, mínimo, condições, moeda e validade | Elegível, parcial, requer revisão ou bloqueada |

Guardar os três resultados independentemente. Uma peça tecnicamente idêntica pode ter oferta vencida. Uma peça substituta autorizada para uma compra continua registrada como alternativa.

### 9.2 Ordem da avaliação

1. Preservar os originais. Normalizar textos auxiliares, medidas e referências sem apagar sufixos relevantes, zeros ou lado.
2. Recuperar candidatos por identificadores e índices existentes. Registrar origem de cada candidato, posição na busca e limites atingidos. SKU do fornecedor não é automaticamente o SKU interno.
3. Examinar família e conflitos críticos antes do score. Considerar posição, lado, diâmetro, medidas, dentes, tensão, material, kit, aplicação e outros atributos obrigatórios da família.
4. Consultar vínculos vigentes de mesma loja, fornecedor, referência e versão técnica. Conflitos atuais prevalecem sobre decisão antiga.
5. Aplicar o motor existente de identidade. Similaridade textual, embeddings e modelos opcionais servem como sinais complementares. Uma pontuação alta nunca remove um conflito crítico.
6. Verificar composição comercial separadamente. Confirmar se a conversão é exata, autorizada e compatível com a forma de venda.
7. Armazenar tipo de relação, decisão, razões positivas, campos ausentes, bloqueios, regra, versão e fontes. Exibir candidatos excluídos e explicar quando a busca foi limitada.
8. Reavaliar apenas os pares dependentes de uma nova evidência, depois recalcular toda a distribuição afetada por custos compartilhados.

### 9.3 Matriz mínima de regressão

| Demanda | Oferta | Resultado esperado |
|---|---|---|
| Mesma referência e marca, atributos compatíveis, UN | UN identificada e preço por peça | Elegível se passar nas regras de identidade e disponibilidade |
| Peça dianteira | Similar traseira | Bloqueio técnico |
| Lado esquerdo | Lado direito | Bloqueio técnico |
| Coroa de 42 dentes | Coroa de 43 dentes | Bloqueio técnico |
| Motor 12 V | Motor 24 V | Bloqueio técnico |
| Peça avulsa | Kit com componentes diferentes | Não converter como pacote de peças idênticas |
| UN | Caixa com 6 idênticas, conteúdo provado | Calcular custo por peça e selecionar caixas inteiras |
| UN | Caixa de quantidade desconhecida | Revisão comercial, sem preço unitário inventado |
| Mesma aplicação, outra marca | Referência não comprovada | Alternativa em revisão, sem fusão canônica |
| Mesmo código em fornecedores diferentes | Descrições tecnicamente conflitantes | Bloquear e investigar escopo do código |
| Referência confirmada | Preço vencido ou saldo zero | Manter identidade, retirar oferta da alocação |
| Descrição vaga, candidatos empatados | Várias peças plausíveis | Solicitar atributo discriminante |
| Busca limitada | Nenhum candidato aprovado | Informar limitação e permitir nova busca |

No primeiro piloto, manter as regras atuais de unidade e embalagem. Liberar conversão entre formas de venda distintas somente após implementar o módulo correspondente, testar os casos negativos e rever a avaliação sintética. A matriz orienta testes adicionais e não modifica os gabaritos existentes.

<a id="cenarios"></a>
## 10. Custo total, cenários e negociação

### 10.1 Modelo comercial

Usar centavos inteiros para totais em BRL e decimal de precisão suficiente para conversões. O custo unitário normalizado serve para comparação. Calcular o subtotal a partir do preço contratado na forma de venda. Por exemplo, uma caixa a R$ 10,00 com três peças custa R$ 10,00, mesmo que a grade mostre R$ 3,33 por peça.

```text
quantidade_base = volumes_inteiros × conteúdo_por_volume
subtotal_oferta = volumes_inteiros × preço_por_volume
mercadoria_fornecedor = soma(subtotais) − descontos_elegíveis
total_fornecedor = mercadoria_fornecedor + frete_aplicável
                   + tributos_adicionais + outras_despesas_confirmadas
total_cenário = soma(total_fornecedor)
```

- Aplicar frete uma vez por grupo de entrega conforme a proposta. Distinguir filiais e remessas. Se houver rateio para exibição, distribuir o resíduo de centavos de forma determinística e reconciliar com o total.
- Avaliar pedido mínimo e frete grátis sobre a base indicada pelo fornecedor. Incluir desconto apenas quando suas condições forem atingidas.
- Registrar vencimentos e prazos separadamente. Só converter prazo de pagamento em valor presente quando houver taxa e convenção aprovadas.
- Separar valor conhecido, custos pendentes e total completo. Comparar economias sobre o mesmo conjunto de itens, quantidades e base de frete e tributos.
- Orçamento aplica-se ao desembolso definido pela loja. No piloto usar o valor completo comprometido. Sem preço fechado, a proposta permanece provisória.

### 10.2 Restrições de alocação

Definir uma variável inteira de volumes por combinação elegível de linha e oferta. Ativar um fornecedor somente quando recebe volume positivo.

1. Cada volume respeita mínimo da oferta e múltiplo. A soma distribuída de uma oferta não excede o saldo da filial, inclusive quando a mesma oferta atende duas linhas.
2. Para cada linha, somar em unidade base. Calcular falta e excesso explicitamente. Excedente depende de regra e autorização. Não reduzir a necessidade original para esconder uma falta.
3. Respeitar marca obrigatória, prazo máximo, validade, orçamento, mínimo por fornecedor e proibição de fracionamento quando configurada.
4. Comparar primeiro o atendimento obrigatório e as rupturas. Classificar planos de mesma cobertura por objetivo comercial. Uma compra vazia nunca vence por ter custo zero.
5. Se não houver solução completa, apresentar o que pode ser atendido e a restrição responsável pelo restante. Não relaxar silenciosamente regra obrigatória.

### 10.3 Evolução do algoritmo

**Etapa A.** Usar o resultado atual de `optimize_stock` como referência de comparação. Registrar que a alocação por preço e saldo pode produzir custo maior com frete ou mínimos.

**Etapa B.** Construir alocação inicial por prioridade. Testar realocação de linhas, consolidação de fornecedores, combinações por lote e impactos de frete. Recalcular o custo completo a cada mudança. Guardar a melhor solução viável observada e informar que a busca é heurística.

**Etapa C.** Se os casos reais exigirem otimização combinatória, avaliar um solucionador inteiro como OR-Tools. Comparar com enumeração exata em instâncias pequenas. Fixar limite de tempo, registrar status, objetivo, versão, parâmetros e prova de otimalidade quando existente. Em tempo esgotado sem solução válida, retornar pendência.

**Validador independente.** Recalcular saldo, quantidade, validade e totais a partir das fontes antes de persistir ou aprovar qualquer cenário, inclusive sugestões manuais. Não confiar em totais vindos do navegador.

| Cenário | Critério após atender as restrições obrigatórias | Desempate |
|---|---|---|
| Menor custo | Menor custo completo entregue | Menor atraso, menos fornecedores, ID estável |
| Equilibrado | Entre os planos dentro da tolerância de custo aprovada, reduzir rupturas, atraso e dispersão | Menor custo, ID estável |
| Mais rápido | Menor atraso das linhas críticas e depois menor prazo máximo | Menor custo, ID estável |

Apresentar apenas cenários distintos. Se o plano mais rápido custar mais, exibir a diferença em reais e os dias ganhos. Se dois cenários atenderem quantidades diferentes, mostrar a diferença antes da comparação de valor.

### 10.4 Caso de teste comercial que continua o exemplo da seção 6

A demanda aprovada para cotar é de 34 unidades. Ambas as ofertas são da mesma peça, com estoque comprovado e validade vigente. O comprador aceita avaliar até duas unidades excedentes. As condições seguintes são fictícias, sem outros encargos.

| Condição | Fornecedor A | Fornecedor B |
|---|---:|---:|
| Venda | Caixa de 6 a R$ 54 | Unidade a R$ 10 |
| Preço efetivo por peça | R$ 9 | R$ 10 |
| Quantidade para cobrir tudo | 6 caixas, 36 peças | 34 peças |
| Mercadoria | R$ 324 | R$ 340 |
| Frete fixo | R$ 40 | R$ 0 |
| Total | R$ 364 | R$ 340 |
| Entrega | 5 dias | 5 dias |

**Resultado esperado.** B atende exatamente à necessidade e custa R$ 24 a menos que comprar tudo em A. Com cinco caixas de A e quatro peças de B, o total seria R$ 270 + R$ 40 + R$ 40 = R$ 350. A melhor oferta unitária não determina a melhor compra.

**Variação.** Se outro item da mesma remessa já exigir o frete de A, cinco caixas de A e quatro unidades de B acrescentam R$ 310. Seis caixas de A acrescentam R$ 324 com sobra. É preciso recalcular o carrinho completo. Se B exigir mínimo superior a R$ 40, a divisão pode ser inviável.

### 10.5 Memória comercial e negociação

Usar como referência apenas preço rastreável, recente segundo política, de mesma peça, base de quantidade e condições comparáveis. Tratar ausência de referência e referência zero como variação desconhecida. Calcular variação percentual sobre referência positiva. Exibir se a base vem de compra efetiva, cotação ou custo cadastral.

Quando a oferta superar a tolerância, gerar uma tarefa com histórico, alternativas e rascunho de mensagem editável. Exemplo fictício para o comprador revisar.

> Olá, estamos cotando 34 unidades do filtro modelo X para entrega em até cinco dias. Conseguem melhorar o valor total com frete e confirmar saldo, validade e condição de pagamento?

Não inventar ofertas concorrentes, volumes futuros ou promessas de fechamento. Uma resposta revisada é nova versão da oferta e dispara revalidação. No piloto, a mensagem fica pronta para cópia.

<a id="decisoes"></a>
## 11. Decisões, aprovação e exportação

### 11.1 Central de decisões

Cada tarefa contém loja, ciclo, revisão, linha ou fornecedor, tipo, gravidade, motivo legível, evidências, opções permitidas, impacto estimado, responsável e prazo. Uma chave de ocorrência evita abrir a mesma pendência a cada execução.

| Situação | Ações disponíveis | Efeito de resolver |
|---|---|---|
| Unidade ausente | Corrigir origem e reimportar, adiar item | Revalidar identidade e preço |
| Alternativa de marca | Autorizar para esta linha, recusar, pedir mais dados | Recalcular elegibilidade sem criar identidade canônica |
| Mínimo não atingido | Redistribuir, solicitar nova condição, excluir fornecedor | Recalcular todo o cenário |
| Orçamento excedido | Adiar itens, redistribuir, pedir revisão do limite | Nova proposta após alteração autorizada |
| Saldo desatualizado | Atualizar ou apresentar nova evidência | Invalidar alocações dependentes |
| Sem oferta | Nova rodada, cotação assistida ou compra parcial | Preservar falta com motivo e responsável |

O botão de aprovação geral nunca contorna bloqueios técnicos. Aceitar uma pendência significa reconhecer uma falta ou escolha permitida e identificada. Rejeitar uma oferta não exclui a necessidade.

### 11.2 Aprovação transacional

1. Carregar versão vigente da reposição, lista, proposta, cenário, política, fontes e decisões. Conferir permissões e eventuais limites.
2. Verificar se o preço venceu, se o saldo mudou, se existe pedido sobreposto ou se houve mudança material de prazo. Definir quais fontes precisam de nova leitura conforme a política.
3. Rodar o validador independente, reconciliar custos e exigir ciência das faltas permitidas. Oferta bloqueada não entra no pedido. Rejeitar cenário vazio.
4. Mostrar exatamente o que será aprovado. Congelar o cenário selecionado sob um identificador de proposta imutável e registrar seu resumo criptográfico.
5. Confirmar com controle de versão, registrar aprovador e evento na mesma transação. Duplo clique retorna a mesma aprovação. Versão obsoleta produz conflito.
6. Se houver alteração material antes da emissão, invalidar a aprovação pelo fluxo existente, preservar o histórico e exigir nova versão aprovada. Após confirmação, usar divergência e reconciliação em vez de reescrever a compra.

### 11.3 Entregáveis da compra

- **Pedido por fornecedor.** Loja, identificação do destinatário, revisão, SKU da loja, código ofertado, descrição confirmada, volumes, unidade de venda, conteúdo, quantidade base, valor de venda, subtotal, condições, frete, total, validade e prazo. Sem preços de terceiros ou anotações internas.
- **Resumo interno.** Custo total, orçamento restante, atendimento, faltas, excessos autorizados, origem dos preços e referências usadas. Exportar CSV/XLSX conforme o formato implementado e JSON de auditoria.
- **Segurança.** Preservar zeros nos códigos, tratar texto não confiável como dado em planilhas, impedir fórmulas injetadas e validar arredondamentos. Testar reabertura no software alvo.
- **Identidade do arquivo.** Incluir loja, ciclo, versão da proposta e fornecedor no nome. Guardar hash, versão e evento de geração. Prévia recebe marca de rascunho. Reexportação usa os dados aprovados. Bloquear nova exportação operacional de versão revogada e conservar cópia histórica identificada.

<a id="dados"></a>
## 12. Persistência e migrações

### 12.1 Base existente e relações propostas

Reaproveitar `replenishments`, `replenishment_events`, `replenishment_sources`, `replenishment_suppliers`, `quotation_rounds`, `quotation_round_suppliers` e `quotation_round_files`. O evento de reposição já tem unicidade por reposição e versão. Não criar outra fonte de verdade para aprovação.

Examinar o escopo de `products`, `product_matches`, `canonical_items`, `correspondences`, `price_history` e `audit_log` antes de reutilizar registros. Um preço extraído de cotação não prova valor pago. Um registro de correspondência antigo pode não indicar loja, filial ou conteúdo da embalagem.

```mermaid
erDiagram
    POLICY_VERSION ||--o{ PURCHASE_CYCLE : governa
    PURCHASE_CYCLE ||--o{ INPUT_SNAPSHOT : captura
    PURCHASE_CYCLE ||--o{ LIST_REVISION : versiona
    LIST_REVISION ||--|{ LIST_LINE : contem
    LIST_REVISION o|--o| REPLENISHMENT : origina
    REPLENISHMENT ||--o{ QUOTATION_ROUND : organiza
    QUOTATION_ROUND ||--o{ OFFER : recebe
    LIST_LINE ||--o{ OFFER_MATCH : avalia
    OFFER ||--o{ OFFER_MATCH : participa
    LIST_REVISION ||--o{ SCENARIO : compara
    SCENARIO ||--o{ ALLOCATION : distribui
    OFFER_MATCH ||--o{ ALLOCATION : fundamenta
    PURCHASE_CYCLE ||--o{ AGENT_RUN : executa
    PURCHASE_CYCLE ||--o{ DECISION_TASK : requer
```

Diagrama conceitual. Uma reposição legada pode existir sem revisão estruturada. Uma revisão em rascunho pode não ter reposição. Se a lista ficar vazia, guardar o resultado da análise no ciclo e não congelar uma requisição vazia.

### 12.2 Extensões propostas

| Entidade proposta | Campos e restrições mínimas |
|---|---|
| `policy_versions` | Loja, versão, JSON validado, estado, autor, vigência, hash. Única por loja e versão |
| `purchase_cycles` | ID, loja, vínculo externo, política, versão de concorrência, revisão ativa, criação e encerramento |
| `input_snapshots` | Ciclo, tipo de fonte, origem, janela, corte, completude, localização dos dados imutáveis e hash |
| `list_revisions` | Ciclo, número, leitura, autor, motivo, data de congelamento, reposição vinculada única e opcional |
| `list_lines` | Revisão, identidade estável da linha, produto externo, SKU textual, unidade, quantidades, prioridade e memória do cálculo |
| `offer_sources` e `offers` | Rodada, fornecedor, versão da fonte, hash, vínculo ao original, localizador de linha, forma de venda, estoque, preço e termos |
| `offer_matches` | Linha, oferta, relação técnica, alternativa, elegibilidade, versão do motor, razões e evidências |
| `scenarios` e `allocations` | Revisão e conjunto de ofertas, objetivo, estado, versão do algoritmo, total, volumes e valores por par |
| `decision_tasks` e `decision_events` | Chave de ocorrência, versão, estado atual e eventos imutáveis com responsável e evidências |
| `agent_runs` | Chave idempotente, entrada, estado, tentativas, posse temporária, erro classificado e saída |
| `product_links` | Vínculos locais confirmados quando os registros existentes não comportarem escopo, validade e revogação |
| `proposal_scenarios` | Vínculo imutável entre evento de proposta, cenário escolhido, hash aprovado e versão do formato |

**Restrições.** Usar chaves estrangeiras e validar que relações pertencem à mesma loja, ciclo, revisão e rodada. Quantidades de alocação positivas e valores monetários tipados. Ativar unicidade por ciclo e número de revisão, por revisão e ID de linha, e por chave de tarefa. Indexar fila por loja e estado, ofertas por rodada e fornecedor e histórico por produto e data. Consultas de lista não carregam anexos binários.

**Compatibilidade do texto legado.** Gerar `Replenishment.lista` como representação de leitura quando couber nos limites existentes. Antes de aceitar uma nova revisão, adaptar todos os consumidores da lista, inclusive o fechamento de rodada e a preparação manual de proposta. Quando houver revisão estruturada, carregar suas linhas diretamente. Impedir fallback silencioso para texto se o vínculo estiver danificado. Para legado sem vínculo, manter `load_demand` e a versão original de interpretação. Não truncar listas grandes.

### 12.3 Sequência de migração

1. Inventariar revisões Alembic e modelo SQLAlchemy. Registrar contagens e exemplos anonimizados de estados legados em ambiente descartável.
2. Adicionar tabelas e vínculos opcionais. Manter as colunas existentes e seus contratos. Preferir novos registros a modificar JSON histórico.
3. Testar banco vazio até `head` e atualização de banco com registros sintéticos na revisão anterior. Conferir chaves, índices, aprovações, fontes e leitura de propostas antigas.
4. Ativar leitura dos dois formatos. Escrever o fluxo novo somente para ciclos iniciados com o recurso habilitado. Comparar em paralelo sem duplicar eventos comerciais.
5. Validar SQLite e PostgreSQL descartáveis, especialmente concorrência, fuso, JSON, restrições e unicidade. Registrar qual ambiente não foi exercitado.
6. Reversão operacional por chave de ativação. Impedir novos ciclos nesse modo, drenar tarefas, preservar consulta a compras já criadas e voltar à interface anterior para compras novas. Não executar downgrade destrutivo sobre registros úteis.

<a id="api"></a>
## 13. API e coordenação resiliente

### 13.1 Superfície atual a preservar

| Método e caminho FastAPI | Uso |
|---|---|
| `GET /api/estoque/erp/lojas` | Lojas disponíveis |
| `GET /api/estoque/erp/{loja}/estoque` | Recomendações sincronizadas |
| `GET /api/estoque/erp/{loja}/mensal?mes=AAAA-MM` | Análise mensal existente |
| `POST /api/estoque/reposicao` | Planejamento por arquivos |
| `POST /api/reposicoes` e `GET /api/reposicoes/{id}` | Criação textual e detalhe da reposição |
| `GET /api/reposicoes/fornecedores` | Cadastro para escolha dos fornecedores |
| `POST /api/reposicoes/{id}/rodadas` | Abrir rodada |
| `POST /api/reposicoes/{id}/rodadas/{rodada}/fornecedores/{cnpj}/pdfs` | Receber PDF |
| `POST /api/reposicoes/{id}/rodadas/{rodada}/encerrar` | Finalizar respostas |
| `POST /api/reposicoes/{id}/eventos` | Transições existentes, inclusive aprovação |

Consultar [rotas de reposições](procurement-intelligence/app/api/replenishment_routes.py) e [rotas de rodadas](procurement-intelligence/app/api/quotation_round_routes.py) para os esquemas atuais. A ponte Next não expõe automaticamente essas rotas.

### 13.2 Novos contratos propostos

Usar prefixo FastAPI `/api/compras/v1`. Caminhos da tabela são relativos. Definir modelos Pydantic com campos extras proibidos e exemplos no OpenAPI. O servidor resolve o escopo de acesso e recalcula valores derivados.

| Método e caminho | Entrada ou efeito | Resposta principal |
|---|---|---|
| `POST /ciclos` | Loja, política, modo e parâmetros da janela | 201 com ID e versão |
| `GET /ciclos/{id}` | Consultar progresso e revisão ativa | 200 com resumo, totais e ações permitidas |
| `POST /ciclos/{id}/analisar` | Iniciar captura e planejamento | 202 com execução persistida |
| `GET /execucoes/{id}` | Consultar progresso | Etapa, contagens e falhas recuperáveis |
| `GET /ciclos/{id}/linhas` | Filtro, ordenação e cursor | Página estável vinculada à revisão |
| `PATCH /ciclos/{id}/linhas/{linha}` | Alterar quantidade ou prioridade, informar motivo | Nova versão e diferenças |
| `POST /ciclos/{id}/congelar` | Validar e criar revisão e reposição vinculada | IDs e versões das duas entidades |
| `POST /rodadas/{id}/tabelas` | CNPJ, arquivo e versão esperada | Fonte, contagens e erros por linha |
| `POST /ciclos/{id}/cenarios` | Conjunto de ofertas, restrições e objetivos | Execução ou cenários versionados |
| `GET /decisoes` | Loja, ciclo, urgência e estado | Pendências paginadas |
| `POST /decisoes/{id}/resolver` | Escolha autorizada, evidência e motivo | Evento e resultados invalidados |
| `POST /ciclos/{id}/propostas` | Selecionar cenário validado | Evento de proposta vinculado ao cenário |
| `GET /propostas/{id}/arquivos/{fornecedor}` | Recuperar arquivo já gerado para aprovação vigente | Arquivo privado ou erro de estado |
| `POST /politicas/simular` | Configuração e leitura histórica | Diferenças sem alterar ciclo ou política vigente |
| `POST /politicas/{id}/publicar` | Confirmação de gestor e versão verificada | Nova política vigente para ciclos futuros |

**Aprovação.** Usar o evento existente `aprovar_proposta` com a versão da reposição, proposta e demais campos exigidos. Validar as regras adicionais no serviço comum, inclusive quando chamado pelo painel antigo. Para compras estruturadas, o encerramento da rodada deve encaminhar as ofertas ao cálculo do cenário sem publicar uma proposta textual paralela. Gerar arquivos após aprovação por tarefa idempotente.

**Comando de exemplo proposto**

```http
POST /api/compras/v1/ciclos
Content-Type: application/json
Idempotency-Key: exemplo-rr-motos-20261213-01

{
  "loja_id": "rr-motos",
  "politica_versao": 4,
  "modo": "cobertura",
  "janela_base_dias": 30
}
```

**Concorrência.** Usar `versao_esperada` nos comandos novos, com validação atômica e retorno da nova versão. Na API legada, manter o nome `versao`. Distinguir versão do ciclo da versão da reposição. Para ações que alterem ambos, conferir as duas na mesma transação. Responder 409 com versão vigente e orientação de recarga em caso de conflito.

**Erros.** Para a API nova, usar corpo estável com `codigo`, `mensagem`, `campo`, `execucao_id` e `recuperavel`. Usar 403 para acesso negado, 404 para recurso ausente ou fora de escopo, 413 para arquivo grande, 422 para formato inválido e 503 para dependência indisponível. Não propagar segredos ou mensagens brutas de serviços externos.

### 13.3 Coordenação e retomada

```text
receber comando autorizado
  localizar recibo por loja + operação + chave idempotente
  se já finalizado com o mesmo conteúdo, devolver resultado anterior
  se a mesma chave tiver outro conteúdo, devolver conflito
  validar estado e versões, reservar trabalho e persistir o recibo
executar a leitura externa fora da transação longa
  produzir resultado intermediário ligado às versões de entrada
abrir transação curta
  confirmar que o executor ainda possui a tarefa e as versões continuam atuais
  se obsoleto, marcar resultado substituído sem sobrescrever decisões
  gravar saída, eventos, estado e próxima tarefa de forma atômica
  encerrar recibo
```

- A unicidade no banco resolve disputa entre duas requisições simultâneas. Uma chave em andamento devolve o mesmo ID de execução. O hash de conteúdo inclui o corpo normalizado e os hashes dos anexos.
- Guardar prazo de posse e identificador de tentativa. Uma tarefa abandonada pode ser retomada. Um executor antigo não consegue concluir depois de perder a posse.
- Repetir apenas falhas transitórias com limite, espera progressiva e variação aleatória. Dados inválidos aguardam correção. Não repetir envios externos de resultado incerto.
- Para automação futura, deduplicar pelo identificador da sincronização, loja e política. Não criar lista concorrente se já existe ciclo ativo para a mesma necessidade. Apresentar as diferenças ao responsável.
- Invalidar em cadeia. Alterar quantidade exige rever alocação e proposta. Corrigir embalagem exige rever elegibilidade e preço. Alterar frete exige recalcular todos os cenários que podem usar o fornecedor. Conservar versões antigas.

<a id="interface"></a>
## 14. Experiência no Next.js

### 14.1 Navegação

| Área proposta | O que aparece primeiro | Ação principal |
|---|---|---|
| Início | Loja, última sincronização, riscos e compras abertas | Continuar compra ou analisar loja |
| Compras | Lista de ciclos e etapa atual | Abrir a compra pelo ID |
| Decisões | Pendências ordenadas por impacto | Resolver e ver o que mudou |
| Agentes | Última execução, fonte, permissão e falha | Executar, testar política ou consultar histórico |
| Fornecedores | Cadastro, condições conhecidas e respostas | Confirmar vínculo e consultar histórico |
| Inteligência de preços | Série por peça e unidade comparável | Examinar variação e origem |
| Configurações | Políticas por loja e versões | Simular, revisar e publicar |

No primeiro corte entregar apenas o necessário dentro de `/compras`. Início e decisões podem ser seções da mesma página. Adiar as telas independentes até haver uso recorrente.

### 14.2 Fluxo da tela de compra

1. **Demanda.** Selecionar loja, modo e data. Mostrar hora da leitura, período, quantidade de SKUs e qualidade dos dados. Amostras devem aparecer claramente como simulação.
2. **Lista.** Grade com SKU, descrição, saldo, cobertura, entrada, sugestão, decisão editável, custo e motivo. Filtros para ruptura, sem preço, pendente e alterado. Detalhe lateral com fórmula e evidências.
3. **Cotações.** Fornecedores em colunas ou cartões com rodada, prazo, resposta, anexos, erros e cobertura. Permitir reprocessar um fornecedor sem perder os demais.
4. **Comparação.** Linhas de necessidade e ofertas lado a lado. Mostrar preço por unidade base e forma real de venda. Abrir prova, alternativas e excluídos sem abandonar a linha.
5. **Aprovação.** Comparar cenários e exibir valor comprometido, saldo do orçamento, prazos, fornecedores, faltas e excessos. Ação final identifica valor e versão. Alteração concorrente exige recarga com resumo das diferenças.
6. **Pedidos.** Arquivos por fornecedor, resumo interno e faltas. Identificar rascunho, aprovado e revogado em todas as saídas.

**Estados obrigatórios.** Carregamento, progresso recuperável, conexão perdida, sessão de portal expirada, leitura parcial, nenhum item necessário, sem oferta, resposta vencida, revisão concorrente e aprovação invalidada. Grade navegável por teclado, mensagens com texto além de cor, filtros preservados ao voltar e ações acessíveis em tela estreita.

**Comando opcional em linguagem natural.** “Planeje a reposição da R&R Motos para 30 dias com até R$ 15 mil.” Converter para loja, horizonte, limite de 1.500.000 centavos e ação de simulação. Mostrar interpretações ambíguas, especialmente se os 30 dias incluem o prazo. Permitir o mesmo caminho por formulário. Uma frase não publica política permanente nem aprova um pedido.

<a id="operacao"></a>
## 15. Segurança, IA e operação

- Manter o piloto em acesso local. A dependência atual verifica conexão direta, Host, origem e cabeçalhos de encaminhamento. Não removê-la para facilitar a integração. Implementar pontes Next com destinos fixos e rotas permitidas, mantendo os controles existentes. Antes de disponibilizar remotamente, projetar e testar autenticação e autorização próprias.
- Usar `PROCUREMENT_ERP_SOURCE_ENV_FILE` apenas no processo de servidor conforme o README. Não copiar arquivos de credenciais, chaves, cookies, dados de sessão ou PDFs para logs, navegador, exemplos ou prompts.
- Tratar anexos, respostas e textos de portal como dados externos. Verificar tipo, tamanho, páginas, linhas e limites de descompactação. Instruções encontradas em documentos não autorizam chamadas de ferramentas.
- Quando houver IA, limitar campos enviados, ferramentas disponíveis e tempo de execução. Validar saída contra esquema e regras determinísticas. Se o modelo falhar, manter cálculos e revisão manual. Registrar versão do modelo e da instrução quando usados, sem armazenar conteúdo sensível desnecessário.
- Restringir acesso a arquivos por loja e compra. Manter originais e trilha de correções conforme política de retenção definida pelo responsável. Preparar restauração testada antes de adotar a base como histórico operacional.
- Registrar eventos com ciclo, tarefa, etapa, versão, duração, resultado, origem e motivo. Mostrar explicação verificável do cálculo e regras aplicadas. Acompanhar falhas por fonte, idade da sincronização, tarefas presas, fila por gravidade e tempo de resolução.
- Prever pausa por agente e fornecedor. A pausa impede novos trabalhos, preserva tarefas existentes e não invalida decisões humanas. Integrações externas futuras precisam de autorização própria, possibilidade de cancelamento e reconciliação de resultados incertos.

<a id="backlog"></a>
## 16. Backlog em ordem de execução

Cada pacote deve produzir uma versão demonstrável, testes e instrução de reversão. A sequência propõe entregas pequenas. O Product Owner pode alterar a ordem de funcionalidades independentes após a primeira compra integrada.

| Pacote | Depende de | Trabalho do Engineer | Critério de aceite observável |
|---|---|---|---|
| P00 · Caracterização | — | Registrar contratos atuais, executar testes e medir o gabarito sem alterar referências | Resultados arquivados e exemplo legível dos formatos estoque e reposição |
| P01 · Ciclo persistente | P00 | Adicionar versão de política inicial, ciclo, leitura e revisão. Criar e recuperar pela API | Reabrir uma compra após reiniciar o servidor retorna a mesma leitura |
| P02 · Lista editável | P01 | Adaptar recomendações e arquivos existentes, salvar ajustes, congelar e vincular reposição | SKU com zero inicial, unidade, origem e quantidade decidida sobrevivem ao ciclo |
| P03 · Rodada com tabelas | P02 | Associar fornecedores cadastrados, abrir rodada, importar duas tabelas, classificar e criar pendências | Reenvio não duplica saldo e conflito técnico não entra na compra |
| P04 · Proposta e arquivos | P03 | Cenário simples de custos completos conhecidos, eventos de aprovação e exportação | Três SKUs terminam em pedidos corretos ou faltas explicadas. Aprovação antiga não libera versão nova |
| P05 · Demanda por cobertura | P02 | Adicionar janelas, entradas, qualidade de dados, políticas e simulação | Reproduzir o exemplo de 34 unidades e identificar entrada tardia e dados ausentes |
| P06 · PDF e memória | P04 | Integrar rodada PDF à representação comum, registrar decisões e revogações | Mesma oferta por PDF e tabela não duplica saldo. Mudança de embalagem exige revisão |
| P07 · Cenários | P04, P05 | Incluir custo por pedido, lotes, prazos, mínimos, orçamento e validação independente | Reproduzir os valores da seção 10 e explicar solução parcial ou inviável |
| P08 · Fila unificada | P06, P07 | Consolidar pendências, histórico de preços e rascunhos de negociação | Resolver uma pendência recalcula somente dependências necessárias e preserva o histórico |
| P09 · Operação recorrente | P08 | Executor persistente, deduplicação por sincronização, pausa e monitoramento | Reinício ou gatilho repetido não gera compra duplicada. Falha de loja fica isolada |
| P10 · Conector de portal | P06, P09 | Habilitar consulta autorizada primeiro em um fornecedor, com sessão e evidências | Expiração interrompe somente o conector, sem registrar saldo falso ou iniciar pedido |

### 16.1 Primeiro corte ponta a ponta, P00 a P04

Usar banco descartável e dados fictícios. Nenhuma comunicação externa. A tabela abaixo é uma especificação para um novo teste isolado. Não adicioná-la ao gabarito histórico.

| SKU | Saldo | Alvo | A | B | Resultado |
|---|---:|---:|---|---|---|
| 0001 | 2 | 10 | 8 UN a R$ 10 | 8 UN a R$ 11 | Comprar 8 de A |
| 0002 | 1 | 6 | 2 UN a R$ 8 | 4 UN a R$ 9 | Comprar 2 de A e 3 de B |
| 0003 | 0 | 3 | Posição incompatível | Embalagem incerta | Nenhuma alocação, falta de 3 |

Preparar identidades técnicas inequívocas nas duas primeiras linhas, embalagem unitária confirmada, frete zero confirmado, sem outros custos, mínimos ou descontos. Permitir divisão e atendimento parcial da lista. Na terceira linha pedir, por exemplo, peça dianteira e oferecer traseira em A. A oferta B precisa de evidência adicional.

1. Criar ciclo e editar a segunda linha para 4. Reabrir e comprovar que a alteração persistiu. Voltar para 5 com justificativa e congelar.
2. Importar as duas tabelas. Confirmar 2 de 3 linhas completas e 13 unidades atendidas de 16 solicitadas, todas em UN neste exemplo.
3. Conferir o pedido A de R$ 96 e o B de R$ 27. Total conhecido de **R$ 123**. A linha 0003 fica no relatório de faltas.
4. Reenviar a tabela de A, atualizar a página e repetir o comando de proposta. As quantidades e o valor permanecem iguais.
5. Reconhecer a falta permitida, aprovar e exportar. Confirmar que os arquivos dos fornecedores não contêm observações internas.
6. Em uma segunda execução, antes de aprovar, corrigir B para comprovar 3 UN elegíveis do item 0003 a R$ 7 cada. O total passa a **R$ 144**. Bloquear a aprovação da proposta anterior e exigir conferência da nova.
7. Em um terceiro teste com orçamento de R$ 120, mostrar conflito ou nova distribuição parcial explícita. Impedir aprovação de R$ 123 sob o limite anterior.

### 16.2 Sugestão de tarefas para começar

- [ ] P00.1 — Marcar no diagrama de dados a origem de cada campo de `RequisitionLine`, `Demand` e `Replenishment`.
- [ ] P00.2 — Cobrir por teste de caracterização o fluxo de SKU duplicado, unidade divergente e reenvio de proposta.
- [ ] P01.1 — Criar migração aditiva em [migrations/versions](procurement-intelligence/migrations/versions/) e testar banco vazio e atualizado.
- [ ] P01.2 — Implementar serviço transacional de criar e consultar ciclo, com recibo de idempotência.
- [ ] P01.3 — Expor rotas locais e conectar criação e retomada em [compras/page.js](app/compras/page.js).
- [ ] P02.1 — Converter resultados do planejador atual em linhas estruturadas, sem reprocessar texto.
- [ ] P02.2 — Registrar revisão e impedir sobrescrita em duas abas abertas.
- [ ] P02.3 — Congelar, vincular reposição e testar leitura pelo caminho novo e pelo legado.
- [ ] P03.1 — Separar leitura e alocação, registrar quem associou a tabela ao fornecedor e preservar a fonte original. A associação manual por si só não comprova autoria do documento.
- [ ] P03.2 — Aplicar a decisão técnica comum e exibir excluídos e pendências com evidências.
- [ ] P04.1 — Persistir cenário, validar totais e publicar proposta pelo serviço de eventos.
- [ ] P04.2 — Aprovar, gerar arquivos, testar revogação e executar o roteiro de R$ 123.

<a id="validacao"></a>
## 17. Testes, métricas e piloto

### 17.1 Comandos de desenvolvimento

Executar no PowerShell a partir da raiz. Para integrar banco e migrações, usar um terminal dedicado com diretório temporário exclusivo. O exemplo cria uma base SQLite descartável. Não reutilizar o endereço do piloto ou credenciais reais nos testes.

```powershell
Set-Location C:\procurement\procurement-intelligence
$runId = [guid]::NewGuid().ToString("N")
$runDir = Join-Path ([System.IO.Path]::GetTempPath()) "vertice-$runId"
New-Item -ItemType Directory -Path $runDir | Out-Null
$env:PROCUREMENT_DATA_DIR = $runDir
$dbFile = (Join-Path $runDir "teste.db").Replace("\", "/")
$env:PROCUREMENT_DATABASE_URL = "sqlite:///$dbFile"
./.venv/Scripts/python.exe -m alembic upgrade head
./.venv/Scripts/python.exe -m alembic current
./.venv/Scripts/python.exe -m pytest -q
```

Conferir o resultado de cada comando antes de avançar. Encerrar o terminal dedicado depois da execução para não reaproveitar as variáveis em uma sessão operacional. Em PostgreSQL, usar base ou esquema descartável e credenciais restritas de teste. Não conectar testes de integração aos ERPs reais.

**Isolamento das integrações.** O banco descartável isola a persistência local. A configuração também pode ler `.erp-local.json` e variáveis herdadas pelo processo. Substituir clientes de ERP, modelos e portais por simuladores nos testes. Usar um ambiente sem credenciais reais e verificar que tentativas de acesso externo falham no teste.

**Suíte focada existente**

```powershell
Set-Location C:\procurement\procurement-intelligence
./.venv/Scripts/python.exe -m pytest -q tests/test_monthly_agent.py tests/test_stock_erp.py tests/test_stock_replenishment.py tests/test_replenishment.py tests/test_quotation_rounds.py tests/test_product_matching.py tests/test_quick_purchase.py tests/test_purchase_draft.py
```

**Matching antes e depois de alterações de regras**

```powershell
Set-Location C:\procurement\procurement-intelligence
$evaluationId = [guid]::NewGuid().ToString("N")
$evaluationFile = Join-Path "output" "vertice-round2-$evaluationId.json"
./.venv/Scripts/python.exe -m examples.evaluate_matching_round2 --json $evaluationFile
```

Registrar qual arquivo corresponde ao antes e ao depois, versão do código, data, configuração e saída do console. O [avaliador](procurement-intelligence/examples/evaluate_matching_round2.py) cria banco temporário. Rodar o mesmo gabarito nas duas versões. Não sobrescrever `output/round2/`. Quando não for necessário salvar detalhes, usar `./.venv/Scripts/python.exe -m examples.evaluate_matching_round2`.

**Superfície da raiz quando afetada**

```powershell
Set-Location C:\procurement
npm.cmd run build
```

Se mudar os scripts de portal ou IA, identificar o executor e as dependências da raiz em [test_agente.py](test_agente.py), [test_revisao_ia.py](test_revisao_ia.py) e [requirements.txt](requirements.txt). Manter sessões e contatos externos simulados. Não presumir que o ambiente Python da API contém as dependências dos scripts da raiz.

### 17.2 Casos obrigatórios além do caminho feliz

| Camada | Testes e invariantes |
|---|---|
| Dados | Fuso, fim exclusivo, devolução posterior, saldo negativo, página ausente, venda duplicada, loja incorreta e SKU textual |
| Demanda | Produto novo, janela incompleta, dias em ruptura, taxa zero, entrada atrasada ou parcialmente recebida |
| Lista | Ajuste humano preservado, mudança de política, duas abas, reabertura e sobreposição com pedido confirmado |
| Rodada | CNPJ divergente, rodada aberta concorrente, reenvio, arquivo quebrado, substituição, encerramento sem respostas |
| Matching | Matriz da seção 9, conflitos críticos com score alto, ambiguidade, busca limitada e memória revogada |
| Comercial | Caixa, kit, descontos por faixa, frete compartilhado, filial, mínimo, prazo, orçamento, saldo dividido e centavos |
| Aprovação | Preço vencido, mudança de proposta, aprovação repetida, tentativa de contorno pelo painel antigo e revogação |
| Resiliência | Reiniciar entre cálculo e persistência, recuperar tarefa, perder posse, resposta atrasada e repetição idempotente |
| Privacidade | Isolamento por loja, exportação sem dados de terceiros, ausência de credenciais e tratamento de fórmula em planilha |
| Interface | Modo exemplo identificado, falha parcial, filtros preservados, teclado, tela estreita e retorno por URL |
| Migrações | Banco novo, atualizado, leitura de pedido antigo e reversão operacional com histórico íntegro |

### 17.3 Métricas com denominadores explícitos

| Métrica | Cálculo |
|---|---|
| Precisão automática | Pares aprovados corretamente ÷ todos os pares aprovados automaticamente |
| Recall automático | Pares compatíveis aprovados corretamente ÷ todos os pares compatíveis do gabarito |
| Cobertura de aprovação automática | Todos os pares aprovados automaticamente ÷ todos os pares avaliados |
| Recall de candidatos Top K | Compatíveis recuperados até K ÷ todos os compatíveis esperados na mesma avaliação |
| Fila de revisão | Pares enviados para revisão ÷ pares avaliados. Reportar também linhas únicas pendentes por compra |
| Cobertura comercial | Linhas integralmente atendidas ÷ linhas positivas decididas. Mostrar parciais e faltas separadas |
| Aceitação de quantidade | Linhas confirmadas sem ajuste ÷ linhas sugeridas que o comprador efetivamente avaliou |
| Economia estimada | Soma da referência comparável menos soma do custo comparável. Dividir pela soma da referência positiva para percentual |
| Tempo operacional | Mediana do tempo ativo do comprador por rodada. Separar espera por fornecedor e processamento automático |
| Qualidade após compra | Rupturas e excesso por loja e categoria após o horizonte, somente com observação de estoque e recebimentos |

Relatar sempre contagem e denominador, inclusive exclusões e motivo. Denominador zero significa indisponível. Não misturar pares do benchmark com linhas de uma compra. Para economia, exibir quantas linhas possuem referência e distinguir economia prevista da realizada.

**Histórico sintético do projeto.** Round 1 tem 10 pares. Round 2 original tem 144 pares, 84 compatíveis e 60 incompatíveis. Foram 48/48 de precisão automática, 48/84 de recall e 48/144 de cobertura de aprovação. O recall de candidatos registrado foi 96,4% no Top 10 e 100% no Top 20. A rodada corrigida registrou 60/60 aprovações corretas, 60/84 de recall automático, 60/144 de cobertura e 60/60 incompatíveis bloqueados. Não deduzir a fila de revisão por subtração sem consultar as decisões. Empates podem variar o Top 10. Esses valores históricos não constituem nova execução nem estimativa de produção.

### 17.4 Piloto supervisionado

1. Fazer o roteiro sintético da seção 16. Garantir que o comprador consegue explicar pelo menos uma quantidade, um bloqueio e um custo final pela interface.
2. Com autorização e dados adequados, selecionar compras históricas representativas de loja, família, fabricante, fornecedor, faixa de giro, embalagem, itens sem oferta e casos ambíguos. Usar somente informações disponíveis na data simulada para evitar vantagem artificial.
3. Rodar o sistema em paralelo ao processo manual. Registrar divergências de quantidade, preço, identidade, prazo e custo. Pedir confirmação independente das decisões técnicas. Tratar a compra anterior como referência observada, não como verdade automática.
4. Propor ao Product Owner o início em uma loja e uma família de giro recorrente. Depois ampliar para a segunda loja, repetindo a validação de unidade, política e fonte.
5. Bloquear expansão se houver equivalência automática crítica incorreta, duplicação de pedido, perda de evidência, vazamento entre lojas ou quebra de aprovação. Corrigir, repetir a bateria e revisar outra vez.
6. Definir metas de tempo, cobertura e tolerância comercial com base nas rodadas observadas. Zero erro na amostra não garante risco zero em produção. Manter revisão humana no piloto.

<a id="entrega"></a>
## 18. Decisões do produto e entrega ao revisor

### 18.1 Questões a resolver antes de ativar regras reais

| Decisão do Product Owner | Comportamento conservador enquanto aberta |
|---|---|
| Qual loja, categoria e fornecedores entram primeiro? | Usar cenário sintético e seleção manual por loja |
| Qual a definição de saldo disponível em CCI e TagPlus? | Preservar o saldo original e sinalizar deduções não confirmadas |
| Há fonte confiável para trânsito, reservas e prazo? | Identificar incerteza e pedir conferência antes de concluir |
| Quantos dias de cobertura, segurança e tolerância por família? | Simular parâmetros de exemplo sem publicar como regra vigente |
| Que marcas e alternativas são aceitas? | Exigir aprovação específica de alternativa e preservar distinção técnica |
| Qual orçamento, alçada e limite de excesso por embalagem? | Apresentar impacto, sem ampliar orçamento nem aceitar excesso automaticamente |
| Como tratar frete, impostos, prazo e compras parciais? | Mostrar custo incompleto, aplicar condições comprovadas e adiar faltas explicitamente |
| Quais integrações podem agir externamente? | Apenas rascunhos, sem envio automático e sem escrita no ERP |

### 18.2 Critério de conclusão de cada pacote

- [ ] Contratos atuais preservados e novos campos documentados, com exemplo de erro.
- [ ] Origem, revisão e regras identificáveis em cada resultado comercial.
- [ ] Casos de sucesso, falha, ambiguidade e repetição cobertos conforme o risco.
- [ ] Migração e reversão operacional testadas quando aplicáveis.
- [ ] Suíte, avaliação comparativa e build registrados conforme superfícies alteradas.
- [ ] Sem alteração não autorizada de dados de referência ou artefatos históricos.
- [ ] Limitações, dados indisponíveis e decisões pendentes comunicados.
- [ ] Revisão independente da versão entregue e nova revisão após correções.

### 18.3 Handoff conforme AGENTS.md

O Product Owner define o pacote e o aceite. O Engineer implementa com acesso de escrita e entrega uma versão identificável, comandos e evidências. O Reviewer trabalha em sessão independente somente leitura, no mesmo workspace, sem elevação ou escrita externa. No CLI, usar `codex -C C:\procurement -s read-only -a never`. Se não for possível executar uma verificação nessas condições, registrar a limitação. O Engineer não aprova o próprio trabalho.

```text
Pacote e escopo
Versão revisável ou relação de arquivos e hashes
Comportamento anterior e novo
Mudanças de API, banco e compatibilidade
Testes executados e resultados
Métricas antes e depois, com denominadores
Evidências do caminho normal e dos bloqueios
Riscos, limitações e instruções de reversão
Decisões pendentes do Product Owner

VERDICT
FINDINGS
TEST RESULTS
```

Para `CHANGES_REQUESTED` ou `REJECTED`, devolver os achados ao Engineer, corrigir e revisar a versão atualizada. Merge e deploy dependem de autorizações explícitas separadas.

**Marco de produto.** A primeira versão cumpre seu objetivo quando o comprador retoma uma compra salva, entende por que cada peça entrou, corrige exceções, compara ofertas confiáveis e exporta pedidos cuja soma reconcilia com a aprovação. Autonomia adicional deve preservar essas propriedades.
