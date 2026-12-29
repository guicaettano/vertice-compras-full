# Status dos agentes do Vértice Compras

Os resultados do painel operacional da V1 estão no [relatório do MVP](MVP_V1_VALIDATION.md). A tabela abaixo registra a Task 02.

Atualizado em 13 de dezembro de 2026 para a Task 02.

| Capacidade | Estado | Evidência |
| --- | --- | --- |
| Interpretação de orçamento, loja e parâmetros | Validado com testes unitários | Valores BRL, conflito com a interface, escopo explícito e ciclo autorizado |
| Seleção de ferramentas e delegação | Validado com integração simulada | Mesmo objetivo com três ferramentas no estoque saudável e cinco na ruptura |
| Estoque, vendas, devoluções e recomendações | Validado com integração simulada | Contratos de leitura reutilizados e base isolada, com cenários de indisponibilidade |
| Identidade, cotação e otimização comercial | Validado com integração simulada | Fluxo de compra com três fornecedores, bloqueio técnico, frete desconhecido e orçamento |
| Respostas OpenAI com function calling | Validado com integração simulada | Transporte HTTP simulado, turnos encadeados, schema, uso persistido e erros |
| Aprovação e exportação | Validado com integração simulada | Portal local e permissões de domínio, aprovação humana simulada e reconciliação do XLSX |
| Continuidade e memória | Validado com integração simulada | Checkpoints, recuperação de histórico, revogação, validade e separação por loja |
| Painel Next.js | Build validado | Estado persistido no backend e recuperação por histórico |
| Leitura de pedidos em trânsito no ERP | Não implementado | Contratos de leitura consultados não fornecem evidência suficiente de trânsito ou reserva |
| Portal Real Duas Rodas via API de compras | Não implementado | Interface de consulta e conector simulado testados. O aplicativo não possui vínculo autorizado e rastreável com uma sessão e filial do portal |
| Execução única que coordena duas lojas | Não implementado | O assistente solicita uma execução por loja |
| Respostas OpenAI e portais com credenciais reais | Implementado sem validação para OpenAI. Conector de produção ausente para portais | A rodada usou somente provedores e transportes simulados |

Veja a [arquitetura](AI_AGENTS_ARCHITECTURE.md) e as [evidências, comandos e handoff](AI_AGENTS_VALIDATION.md).

