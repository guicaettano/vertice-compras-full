# Vértice Compras — MVP de três telas

A rota `/compras` abre em **Estoque e vendas**. A navegação principal contém três telas.

1. **Estoque e vendas.** Escolha a aba da loja. R&R Motos usa CCI e R&R Autopeças usa TagPlus. Cada loja tem uma aba **Estoque**, com o saldo sincronizado, e uma aba **Vendas**, com a consulta por mês. Selecione o período e os dias de cobertura para analisar a demanda da loja ativa.
2. **Lista de pedidos.** Confira as peças que precisam de reposição, ajuste as quantidades e exporte a lista. A justificativa de cada produto mostra os dados usados na análise.
3. **Comparação entre fornecedores.** Envie de duas a dez cotações diretamente em PDF pesquisável, CSV ou XLSX. Informe o fornecedor de cada arquivo para ver as sugestões por fornecedor e consultar os preços e as linhas de origem. Ofertas sem identidade ou condições comparáveis aparecem para conferência.

A análise automática cruza as quantidades vendidas com o saldo pelo código do produto. Para R&R Autopeças, quando o Estoque Operator está configurado, a análise usa o catálogo sincronizado e consulta as vendas no TagPlus. Para R&R Motos, a leitura direta do CCI tem prioridade quando configurada. A procedência e os avisos de estoque desatualizado acompanham a análise. Se houver vendas sem produto identificável, a Lista de pedidos abre em modo preliminar com as sugestões calculadas a partir das vendas identificadas. A exportação e a cotação vinculada à lista ficam bloqueadas até a correção dos registros no ERP e uma nova análise. A comparação direta usa os arquivos enviados na própria tela.

As rotas explícitas de compatibilidade preservam o acesso ao histórico, à importação independente e ao resultado de compras antigas.

## Validação local

```powershell
Set-Location C:/procurement/procurement-intelligence
./.venv/Scripts/python.exe -m pytest -q
Set-Location C:/procurement
node --test tests/purchase-bridge.test.mjs
npm.cmd run build
./.venv/Scripts/python.exe tests/purchase-ui-smoke.py
```

O teste de navegador usa SQLite descartável e fontes sintéticas para os dois ERPs. Verifica a comparação direta, a troca de loja na consulta, a demanda, a persistência da quantidade, a lista exportada e a cotação de três fornecedores vinculada à lista. As portas 8000 e 3181 precisam estar disponíveis durante o teste.

Passaram 416 testes Python, sete testes da ponte Next.js, o build e o teste de navegador. O localhost também exibiu estoque e vendas reais de R&R Motos. A análise real de 90 dias do CCI encontrou vendas sem produto identificável e continua sujeita ao bloqueio de qualidade dos dados.

No diagnóstico de 30 dias de R&R Motos, as 151 linhas sem código eram descontos no total da venda. A análise automática do CCI desconsidera esses lançamentos financeiros e calcula a demanda pelo código e pelas quantidades registradas, sem exigir unidade de medida nesta etapa. As regras comerciais da comparação de ofertas continuam aplicáveis.

A revisão independente foi iniciada em modo somente leitura e ficou sem parecer. O ambiente do Reviewer não conseguiu abrir os arquivos do workspace.
