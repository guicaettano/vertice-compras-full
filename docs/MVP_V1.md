# Vértice Compras V1

O painel de compras atende lojas de autopeças e motopeças. A operação começa em `/compras` e oferece Demanda, Comparação, Histórico e Configurações.

| Agente | Responsabilidade | Serviços usados |
| --- | --- | --- |
| Demanda e Pedidos | Preparar, conferir e exportar necessidades por loja | Leitura de estoque e vendas, cálculo de cobertura e ciclo versionado |
| Comparação de Cotações | Receber respostas, conferir equivalências, calcular uma proposta e separar pedidos | Importação, catálogo, matching, revisão, otimização e exportação |

O comprador pode iniciar com uma análise de estoque ou importar uma lista própria. Nos dois casos, as quantidades decididas são persistidas. O comprador solicita as cotações e anexa as respostas no painel. Confirma a proposta antes de baixar os pedidos destinados aos fornecedores.

O Next.js usa uma ponte local com rotas permitidas para a API FastAPI. SQLAlchemy e Alembic gerenciam a base SQLite ou PostgreSQL. Revisões preservam o estado da lista e da proposta. Os contratos de leitura do Estoque Operator vinculam R&R Motos ao CCI e R&R Autopeças ao TagPlus por meio do Supabase. A configuração de integração fica no servidor.

Compatibilidade técnica, alternativa por aplicação e comparabilidade comercial são avaliadas em campos distintos. O motor de cobertura, o matching e o cálculo comercial executam localmente. Componentes de coordenação, ferramentas e provedores continuam acessíveis na área técnica.

Consulte o [manual do comprador](MVP_V1_USER_GUIDE.md), a [validação local](MVP_V1_VALIDATION.md) e o [roadmap](MVP_V1_ROADMAP.md).
