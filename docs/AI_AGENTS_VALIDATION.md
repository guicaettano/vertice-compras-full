# Validação da Task 02

## Linha de base

| Execução | Aprovados | Falhas | Erros | Fora do recorte |
| --- | ---: | ---: | ---: | ---: |
| pytest completo | 251 | 16 | 35 | 0 |
| Agentes, planejamento, ciclos e operações | 75 | 15 | 32 | 180 |

| Origem | Casos observados antes das alterações |
| --- | --- |
| Contrato e fixture | Política sem `loja_id` e com `alerta_aumento_percentual`; política vigente usa `tolerancia_aumento_bps`. Fixtures usavam nomes antigos de limites e permissões. |
| Entidade inexistente | Comprador e cotação importavam `Offer`, `PurchaseLine` e `StorePolicy`. Ofertas e linhas ficam no estado versionado do ciclo. A política persistida é `StorePolicyVersion`. |
| Cadastro de fornecedor | Teste de cotação enviava `nome_normalizado` ao `Supplier`. O cadastro da reposição e rodada usa `ReplenishmentSupplier`, com CNPJ. |
| Configuração | `Settings` não declarava `llm_provider`, mas a resolução do runtime o consultava. |
| Permissões | Teste comparava mensagem com maiúscula e minúscula divergentes e construía ciclos com campos inexistentes. |
| Migração e concorrência | A revisão 0007 tentava remover tabelas antes de adquirir a trava de escrita e conferir evidências em um downgrade até 0004. |

## Fluxos sintéticos

- O mesmo objetivo de estoque chama três ferramentas e termina sem ciclo com estoque saudável. Em ruptura, chama cinco ferramentas e cria uma lista com os SKUs A e B. O SKU saudável fica fora.
- Uma demanda de R$ 1.200,00 com teto de R$ 1.000,00 chama redistribuição. A política que permite atendimento parcial mantém a linha prioritária de R$ 800,00 e adia a outra. A política restritiva bloqueia o cenário e a minuta.
- A compra completa usa o objetivo de R$ 2.000,00 em 30 dias para R&R Motos. P1 precisa de 100 unidades, P2 está em ruptura e P3 está saudável. O fornecedor A oferece 60 de P1 a R$ 10,00 e uma P2 com posição incompatível. B oferece 40 unidades a R$ 11,00, com pedido mínimo. C oferece preço menor com frete desconhecido. O custo conhecido selecionado é R$ 1.040,00 em dois pedidos preliminares. P2 aparece em faltas. CSV e Excel foram importados no fluxo; o texto malicioso de uma descrição é tratado como dado externo.
- O operador simulado congela a lista, abre a rodada e aprova a proposta. O teste verifica o bloqueio de exportação antes da aprovação, os arquivos separados por fornecedor, reconciliação, histórico e repetição de comandos.
- Testes Responses usam HTTP simulado para argumentos inválidos, chamadas múltiplas, nova ferramenta em outro turno, schema inválido, timeout, 429, 503, 401 e resposta incompleta. O checkpoint permite recuperar progresso sem reaplicar uma ferramenta concluída.
- Testes de memória usam transações separadas para isolar lojas, manter decisão pontual no ciclo original, preservar rejeição, suspender vínculo por mudança de referência ou embalagem, revogar e consultar preço histórico.

## Benchmark histórico reproduzido

Round 2, 144 pares sintéticos, 84 positivos e 60 negativos.

| Medida | Resultado |
| --- | ---: |
| Precisão automática | 60/60 (100%) |
| Recall automático | 60/84 (71,43%) |
| Cobertura automática | 60/144 (41,67%) |
| Recall de candidatos Top 10 | 84/84 (100%) |
| Recall de candidatos Top 20 | 84/84 (100%) |
| Fila de revisão | 24/144 |
| Falsos positivos automáticos | 0/60 negativos |
| Falsos negativos do automático | 24/84 positivos, encaminhados à revisão |
| Incompatíveis bloqueados | 60/60 |

## Reprodução local

Execute o backend de teste em um PowerShell, usando uma base nova.

```powershell
Set-Location C:/procurement/procurement-intelligence
$env:PROCUREMENT_DATA_DIR = Join-Path ([System.IO.Path]::GetTempPath()) ('vertice-task02-' + [guid]::NewGuid())
$env:PROCUREMENT_DATABASE_URL = 'sqlite:///' + ($env:PROCUREMENT_DATA_DIR -replace '\\','/') + '/procurement.db'
$env:PROCUREMENT_LLM_PROVIDER = 'deterministico'
$env:PROCUREMENT_ERP_SOURCE_ENV_FILE = Join-Path $env:PROCUREMENT_DATA_DIR 'erp-teste.env'
./.venv/Scripts/python.exe -m alembic upgrade head
./.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Na raiz, rode `npm.cmd run dev` e abra [o painel local](http://localhost:3000/compras?agentes=1). Veja a execução e a loja em **Assistente de compras**, e consulte as execuções persistidas em **Agentes e políticas**.

```powershell
Set-Location C:/procurement/procurement-intelligence
./.venv/Scripts/python.exe -m pytest -q
./.venv/Scripts/python.exe -m pytest -q tests -k "agent or planning or purchase_cycle or operations"
./.venv/Scripts/python.exe -m examples.evaluate_matching_round2
Set-Location C:/procurement
npm.cmd run build
node --test tests/purchase-bridge.test.mjs
```

## Handoff para revisão independente

A raiz disponibilizada não possui metadados Git. A referência revisável é o conteúdo dos arquivos listados aqui no workspace `C:/procurement`. O Reviewer deve trabalhar em uma sessão somente leitura, confrontar os testes com as rotas normais e entregar `VERDICT`, `FINDINGS` e `TEST RESULTS`.

- Backend: `app/agents/{coordinator,objectives,runtime,context,guardrails,inventory_agent,sourcing_agent,purchasing_agent,supplier_connector}.py`, ferramentas em `app/agents/tools/`, memória em `app/agents/memory/product_links.py`, `app/config.py`, `app/main.py` e a proteção de downgrade em `migrations/versions/0007_agents_memory_policies.py`.
- Frontend: `app/compras/agents_panel.js`.
- Testes novos: `test_agent_objectives.py`, `test_agent_dynamic_execution.py`, `test_agent_purchase_flow.py`, `test_agent_memory_continuity.py`.
- Testes existentes e fixtures: `tests/conftest.py`, `test_agents_integration.py`, `test_guardrails.py`, `test_inventory_agent.py`, `test_purchasing_agent.py`, `test_sourcing_agent.py`.

Prioridades para a revisão incluem o teto comercial persistido na proposta, a vinculação de uma única loja e revisão, acesso a fontes por ID, consentimento de aprovação, reexecução após interrupção, migração com escritor concorrente e limpeza dos dados que chegam ao provedor.
