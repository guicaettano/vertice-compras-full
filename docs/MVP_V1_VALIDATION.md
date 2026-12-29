# Validação do Vértice Compras V1

## Iniciar o piloto local

Use uma base descartável em homologação. Em um PowerShell, inicie o backend.

```powershell
Set-Location C:/procurement/procurement-intelligence
$env:PROCUREMENT_DATA_DIR = Join-Path ([System.IO.Path]::GetTempPath()) ('vertice-v1-' + [guid]::NewGuid())
$env:PROCUREMENT_DATABASE_URL = 'sqlite:///' + ($env:PROCUREMENT_DATA_DIR -replace '\\','/') + '/procurement.db'
$env:PROCUREMENT_LLM_PROVIDER = 'deterministico'
$env:PROCUREMENT_ERP_SOURCE_ENV_FILE = Join-Path $env:PROCUREMENT_DATA_DIR 'erp-teste.env'
./.venv/Scripts/python.exe -m alembic upgrade head
./.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Na raiz, rode `npm.cmd run dev` e abra [Compras](http://127.0.0.1:3000/compras). Use os dados de demonstração ou documentos sintéticos. Configure a integração real no servidor somente para a rodada de homologação autorizada.

## Reproduzir os testes

```powershell
Set-Location C:/procurement/procurement-intelligence
./.venv/Scripts/python.exe -m pytest -q
./.venv/Scripts/python.exe -m examples.evaluate_matching_round2
Set-Location C:/procurement
npm.cmd run build
node --test tests/purchase-bridge.test.mjs
./.venv/Scripts/python.exe tests/purchase-ui-smoke.py
```

O teste de navegador usa Chrome e Playwright, portas locais 8000 e 3181 e SQLite descartável. `VERTICE_SMOKE_EVIDENCE` indica o diretório opcional das evidências sintéticas. Rode o teste com as duas portas livres.

## Linha de base

O Engineer confirmou 368 testes Python aprovados. Na raiz, a ponte Next.js tinha três testes aprovados antes da alteração.

| Verificação | Resultado após a implementação |
| --- | --- |
| Suíte Python | 377 aprovados em 89,48 s, com um aviso de depreciação do Starlette/httpx. |
| Integração V1 isolada | 9 aprovados em 14,87 s. |
| Ponte Next.js | 4 aprovados. |
| Build Next.js | Concluído com sucesso. |
| Migração SQLite | `alembic upgrade head` aplicado em base vazia. `alembic current` retornou `0007_agents_memory_policies (head)`. |

## Cenários de integração

| Cenário | Resultado verificado |
| --- | --- |
| Cobertura e persistência | Quantidades 25, 0 e 15. Edição em lote, reabertura após reinício e exclusão da exportação externa. |
| Comparação de dois fornecedores | R$ 225,00 + R$ 120,00 = R$ 345,00. Alteração manual levou o total a R$ 370,00. Restaurar a recomendação retornou R$ 345,00. |
| Entrada independente e arquivos | Lista XLSX externa, rodada com PDF, XLSX e CSV, identificação por CNPJ, valores em BRL, recuperação do original e reprocessamento. |
| Bloqueios | Posição, lado, quantidade de dentes e tensão divergentes, além de embalagem ausente. |
| Revisão supervisionada | Registro humano, publicação autorizada, escopo por loja e fornecedor, reutilização, revogação e JSONL filtrado. |
| Falhas operacionais | ERP indisponível, arquivo inválido sem perda de outra cotação, revisão concorrente, repetição de requisição, custos incompletos e revogação de exportação. |

## Integrações

| Integração | Evidência nesta entrega |
| --- | --- |
| Estoque Operator e Supabase | Código de leitura exercitado com cliente simulado. Acesso real e consistência dos saldos serão conferidos em homologação. |
| CCI de R&R Motos | Cálculo de cobertura validado com movimentos, devoluções e estoque simulados. |
| TagPlus de R&R Autopeças | Rota de leitura existente e seleção da loja preservadas. A jornada de navegador usou arquivo sintético para esta loja. |
| OpenAI e AgentRunner | Contrato de transporte HTTP simulado e execução do runtime com provedor simulado. A jornada de navegador executou em modo determinístico. |
| SQLite e PostgreSQL | SQLite descartável nos testes. PostgreSQL pendente de ambiente de homologação. |

## Benchmark de matching

Round 2 corrigida tem 144 pares sintéticos, com 84 positivos e 60 negativos. A execução da V1 reproduziu as medidas da rodada corrigida. As regras do motor canônico e os rótulos foram preservados. Empates podem mudar a recuperação no Top 10 entre execuções. [Resultados desta execução](../procurement-intelligence/output/mvp-v1/matching-round2.json)

| Medida | V1 |
| --- | ---: |
| Precisão automática | 60/60 (100%) |
| Recall automático | 60/84 (71,43%) |
| Cobertura automática | 60/144 (41,67%) |
| Recall de candidatos Top 10 | 84/84 (100%) |
| Recall de candidatos Top 20 | 84/84 (100%) |
| Fila de revisão | 24/144 (16,67%) |
| Falsos positivos automáticos | 0/60 negativos |
| Falsos negativos automáticos | 24/84 positivos, encaminhados à revisão |
| Bloqueio dos incompatíveis | 60/60 |

## Navegador e planilhas

O smoke com Chrome verificou a análise de demonstração, a exportação da lista, a reabertura pelo histórico, a edição persistida após recarga, o upload e reprocessamento de CSV, a decisão humana, a seleção manual e a aprovação. O XLSX conferido contém SKU `0001`, 7 unidades e total de R$ 70,00. O teste também importou uma lista externa com 25 unidades do SKU `0010`, conferiu a largura móvel e verificou a ausência de erros JavaScript e HTTP na jornada exercitada.

- [Captura da análise de demonstração](C:/Users/guica/.codex/visualizations/2026/12/14/01a2745e-a501-7893-bc32-062c2c60fccc/demanda-demonstracao.png)
- [Captura da comparação e decisão humana](C:/Users/guica/.codex/visualizations/2026/12/14/01a2745e-a501-7893-bc32-062c2c60fccc/comparacao-sintetica.png)
- [Captura do pedido aprovado](C:/Users/guica/.codex/visualizations/2026/12/14/01a2745e-a501-7893-bc32-062c2c60fccc/pedido-aprovado.png)
- [Lista para cotação exportada](C:/Users/guica/.codex/visualizations/2026/12/14/01a2745e-a501-7893-bc32-062c2c60fccc/lista-demonstracao.xlsx) e [pedido sintético](C:/Users/guica/.codex/visualizations/2026/12/14/01a2745e-a501-7893-bc32-062c2c60fccc/pedido-sintetico.xlsx)

## Limites de homologação

- ERP e Supabase exigem uma rodada autorizada com as duas lojas. O motor recebe evidência de vendas e saldo pelos contratos existentes. A leitura de mercadoria em trânsito exige confirmação manual.
- OpenAI requer homologação autorizada com modelo real. Os testes simulados dispensam chamadas pagas e o painel operacional usa os serviços determinísticos.
- PostgreSQL não foi exercitado neste ambiente. O daemon do Docker Desktop estava indisponível e os binários PostgreSQL estavam ausentes do PATH.
- As planilhas de fornecedores devem apresentar dados de identificação, unidade e embalagem compatíveis. Use CSV ou XLSX quando o PDF não puder ser lido.
- O catálogo sincronizado consultado pela V1 carece de filtros de marca e categoria. Os filtros na análise inicial estão disponíveis para a demonstração. A tabela permite pesquisar atributos presentes na lista.
- A análise por cobertura usa janela de 30, 60, 90 dias ou um mês selecionado. A análise mensal avulsa anterior mantém sua semântica de repor pela venda líquida do próprio mês.
- A rodada existente identifica cada fornecedor pelo CNPJ cadastrado, inclusive em comparações preliminares. A disponibilidade do arquivo e as condições comerciais são conferidas separadamente.
- O fluxo comercial valida oferta avulsa com embalagem de uma unidade e unidade explícita correspondente à demanda. Conversões de embalagens e unidades exigem evidência adicional. Extrações em PDF dependem de texto pesquisável e emitente verificável. Documentos digitalizados precisam de uma versão em tabela ou PDF pesquisável.
- A revisão guiada usa evidências do motor e a decisão humana. A assistência de IA sob demanda permanece nas ferramentas técnicas. A extração de totais depende da estrutura do documento, e a reconciliação verificada aqui cobre os pedidos gerados.

## Volume sintético

O benchmark cruza 10, 100, 500 e 1.000 produtos com 2, 5 e 10 fornecedores, totalizando 12 combinações. No maior caso, com 10 mil ofertas CSV, a extração levou 2,336 s, o matching 39,785 s e a alocação 1,445 s. O pico medido por `tracemalloc` foi 58,29 MiB e o contador do provedor simulado ficou em zero. O teste mede o processamento Python instrumentado. Persistência, rede e renderização ficam fora desta medição. [Resultados das doze combinações](../procurement-intelligence/output/mvp-v1/volume.jsonl)

## Handoff para revisão independente

A referência revisável é `C:/procurement`. Esta cópia do workspace está sem metadados Git. Abra uma sessão independente somente leitura e verifique os arquivos de implementação, as evidências sintéticas e os comandos desta página. A revisão deve emitir `VERDICT`, `FINDINGS` e `TEST RESULTS`.

| Superfície | Arquivos para revisão |
| --- | --- |
| Frontend | Novo `app/compras/mvp.js`. Alterados `app/compras/{page,cycles,demand,round}.js`, `app/compras/cycles.css` e `lib/purchase-bridge.mjs`. |
| Backend | Em `procurement-intelligence`, novo `app/application/reviews.py`; alterados `app/api/purchase_cycle_routes.py`, `app/application/{__init__,demand,presentation}.py`, `app/ingestion/stock_tables.py`, `app/planning/{cycle,scenarios}.py` e `app/workflows/{purchase_cycle,proposals,sourcing}.py`. |
| Testes e medições | Alterados `tests/purchase-bridge.test.mjs` e `tests/purchase-ui-smoke.py`. Novos `procurement-intelligence/tests/test_mvp_v1.py`, `procurement-intelligence/examples/benchmark_mvp_v1.py` e os resultados `volume.jsonl` e `matching-round2.json` em `procurement-intelligence/output/mvp-v1/`. |
| Documentação | Novos `docs/MVP_V1.md`, `docs/MVP_V1_VALIDATION.md`, `docs/MVP_V1_USER_GUIDE.md`, `docs/MVP_V1_ROADMAP.md` e `docs/MATCHING_TRAINING_DATA.md`. Atualizados `README.md`, `docs/AI_AGENTS_ARCHITECTURE.md` e `docs/AI_AGENTS_IMPLEMENTATION_STATUS.md`. |
| Migrações | O MVP usa as tabelas e colunas existentes de revisões, fontes, vínculos e exportações. A cadeia Alembic até `0007_agents_memory_policies` foi aplicada em SQLite descartável pelos testes de integração. |

## Critérios de aceite e evidências

| Critério | Evidência |
| --- | --- |
| Apenas dois agentes visíveis na experiência principal | Demanda e Comparação no painel. Ferramentas técnicas abertas por Configurações. |
| Interface operacional simplificada | Navegação de quatro seções e fluxo no Chrome sem terminal ou Swagger para o comprador. |
| Seleção correta da loja | Chrome com R&R Motos e importação independente em R&R Autopeças. Teste de isolamento de vínculos. |
| Consulta ao estoque integrada | Cobertura com CCI simulado e teste de ERP indisponível. Credenciais e conexão reais pendentes de homologação. |
| Cálculo de demanda rastreável | A, B e C retornaram 25, 0 e 15 unidades. Evidências e parâmetros persistidos no ciclo. |
| Lista editável e persistente | Edição e recarga no Chrome. Ajuste em lote, conflito de revisão e reinício do backend nos testes de integração. |
| Exportação da lista em Excel | Modelo, lista externa e exportação interna reconciliados nos testes. Lista externa validada no Chrome. |
| Importação independente de lista de necessidades | XLSX externo importado no Chrome, com SKU `0010` preservado. |
| Upload de múltiplos fornecedores | Rodada sintética com três fornecedores em integração; associação por CNPJ. |
| Processamento de PDF, XLSX e CSV | Os três formatos exercitados em integração; CSV exercitado no navegador. |
| Matching técnico especializado | Evidências na tabela comparativa, teste de associação e benchmark Round 2. |
| Bloqueio de incompatibilidades críticas | Round 2 bloqueou 60/60 incompatíveis. Teste de API rejeita aprovação humana como mesma peça para conflito de posição. |
| Comparativo de preços lado a lado | Tabela por necessidade e fornecedor inspecionada no navegador. |
| Seleção manual de fornecedores elegíveis | Escolha registrada no Chrome. Integração troca a oferta e restaura a recomendação. |
| Recálculo dos totais | R$ 345,00 na recomendação de dois fornecedores e R$ 370,00 após troca manual. |
| Revisão de produtos ambíguos | Conferência humana de referência no Chrome; reuso, escopo e revogação em integração. |
| Registro das decisões humanas | Decisão com motivo no histórico e persistência verificada pelo teste de revisão. |
| Coleta estruturada para treinamento futuro | Exportação JSONL interna autorizada em teste. Casos ambíguos ficam fora dos exemplos confirmados. |
| Geração de pedidos por fornecedor | Teste de R$ 345,00 resultou em pedidos de R$ 225,00 e R$ 120,00. Chrome gerou um pedido sintético de R$ 70,00. |
| Exportação XLSX | Arquivos individuais e ZIP conferidos em integração. SKU `0001`, 7 unidades e R$ 70,00 reconciliados no Chrome. |
| Histórico funcional | Reabertura da análise e atualização após reload exercitadas no Chrome. |
| Funcionamento em modo determinístico | Navegador e testes sintéticos executados com serviços determinísticos. |
| Agentes validados com provedor simulado | Testes existentes de seleção de ferramentas, contexto e continuidade. |
| Integração de IA preparada para homologação real | Contrato de transporte HTTP simulado; execução real pendente. |
| Testes automatizados aprovados | Suíte Python, benchmark e testes da ponte descritos no relatório. |
| Fluxos completos validados no navegador | Demanda, exportação, persistência, revisão humana, escolha, aprovação, download e importação independente verificados. A matriz de formatos e a rodada com três fornecedores foram exercitadas na API. |
| Documentação atualizada | Escopo, validação, manual, roadmap e orientação para dados de aprendizado. |
| Nenhum dado real alterado | Dados e documentos dos testes são sintéticos. SQLite temporário. |
| Nenhum pedido enviado automaticamente | Fluxo termina na exportação após aprovação humana. |
