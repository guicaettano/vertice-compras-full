# Manual do Vértice Compras

## Consultar vendas

Abra [Vendas](http://localhost:3000/compras?aba=vendas), selecione **R&R Motos · CCI** ou **R&R Autopeças · TagPlus** e escolha o mês. A tabela mostra a data, o código da venda, a peça, a quantidade e, quando informados pela fonte, a unidade, o valor da linha e a situação.

O CCI usa as vendas que o conector Firebird sincroniza com o Estoque Operator. O TagPlus consulta sua API com a credencial da loja. A tela de vendas serve para consulta.

## Descobrir o que comprar

1. Abra **Demanda**, informe seu nome e escolha a loja.
2. Selecione **Integração direta com o ERP**, informe o período e a cobertura desejada e clique em **Puxar demanda do estoque**. O Vértice lê estoque e vendas do CCI ou do TagPlus e calcula a sugestão. Para usar um plano já calculado, escolha **Plano do Estoque Operator**.
3. Confira a quantidade sugerida, o saldo e os custos conhecidos. Abra o SKU para ver a origem e, quando permitido, registrar a quantidade decidida. Grupos com vários cadastros e peças sem unidade confirmada ficam pendentes. Confira a sugestão original no detalhe, corrija os dados no sistema de origem e puxe a demanda novamente. Use a seleção da tabela para retirar produtos ou restaurar sugestões em lote.
4. Baixe **Exportar modelo preenchível** para encaminhar aos fornecedores. Use **Exportar lista interna** para conferência própria.
5. Clique em **Comparar cotações** para levar a lista conferida à rodada.

Em **Opções da análise**, informe o estoque de segurança se necessário. **Cobertura com dados sincronizados** usa o catálogo da integração anterior. Para aprender o fluxo, use **Analisar com dados de demonstração**.

Quando o catálogo sincronizado estiver sem unidade de compra, a sugestão permanece na conferência interna. Para uma compra pontual, confira o SKU, a unidade e a quantidade e importe uma lista revisada em **Comparação**.

## Comparar respostas de fornecedores

1. Se já tiver uma lista, abra **Comparação** e importe o CSV ou XLSX com SKU, descrição, unidade e quantidade. Também é possível cadastrar as peças manualmente.
2. Selecione os fornecedores da rodada e confirme o CNPJ. Anexe separadamente o arquivo de cada fornecedor. Ao corrigir uma resposta, informe o motivo e anexe a versão atualizada. Para conferir novamente a extração do arquivo vigente, abra **Reprocessar** no cartão do fornecedor.
3. Abra a comparação e selecione uma célula para conferir o preço, a embalagem, a unidade e a origem. Registre a decisão nas ofertas pendentes. Autorize uma alternativa somente depois de conferir sua aplicação.
4. Calcule a recomendação. Revise faltas, frete, custos adicionais, quantidades e total. Gere e aprove a proposta após a conferência.
5. Baixe o pedido de cada fornecedor ou use **Todos os pedidos**. O resumo interno e o relatório de faltas têm links próprios.

## Retomar o trabalho

Use **Histórico** para reabrir uma compra salva. Use **Atualizar compra** se outra revisão tiver sido registrada durante sua sessão. Em **Configurações**, salve a loja e o padrão de análise deste navegador.
