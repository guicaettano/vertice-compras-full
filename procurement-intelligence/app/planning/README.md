# Planejamento do piloto

As duas simulações são locais, sem gravação e com exemplos em `/docs`. A API exige conexão direta pelo endereço de loopback. Os dados exemplificam cenários fictícios.

## Cobertura

`POST /api/compras/v1/politicas/simular` recebe uma linha de estoque normalizada e uma política. O campo opcional `comparar_com` permite medir a diferença de quantidade entre políticas com a mesma leitura. A política simulada não é publicada.

O corte é a data local na Bahia. A janela de 30, 60 ou 90 dias termina no início dessa data, que também corresponde ao dia 1 da projeção. Cada janela deve trazer os totais observados em unidade base, já deduplicados, sem cancelamentos e com devoluções vinculadas. O cálculo usa somente a janela escolhida. O piloto recebe esses totais de forma explícita e não valida aqui a paginação ou os movimentos brutos do ERP.

O saldo físico exige reservas conhecidas. O saldo do tipo `disponivel` já as descontou. Uma entrada indica o saldo ainda pendente de recebimento. A lista vazia confirma ausência de entradas. Omissão deixa o resultado provisório. Omitir disponibilidade diária usa a janela inteira com aviso. Produto sem giro e sem observação exige conferência.

O modo `cobertura` de `POST /api/compras/v1/ciclos` exige a simulação em cada linha. A API recalcula SKU, unidade, saldo disponível, alvo e entrada elegível e recusa divergência ou pendência. O retorno de erro de validação usa HTTP 422. O comprador pode editar a quantidade com justificativa depois de salvar.

## Cenários

`POST /api/compras/v1/cenarios/simular` recebe preços em centavos por volume e estoques em volumes inteiros. Todas as ofertas devem ter passado previamente pela identificação técnica. Use o mesmo identificador de oferta para compartilhar seu saldo entre linhas do mesmo SKU. Cada entrega representa uma remessa, com mínimo, desconto fixo por faixa e isenção de frete avaliados sobre a mercadoria bruta. Frete ou despesas desconhecidas deixam o total incompleto. A validade informada inclui o último dia. O prazo máximo por linha bloqueia entregas de prazo desconhecido.

A busca é heurística. Atende as linhas por prioridade e ID, depois compara custos e prazos. Acima de 100 linhas ou 300 combinações, usa uma passagem por prioridade e preço por unidade com conferência de custos. Essa passagem remove remessas abaixo do mínimo sem tentar redistribuí-las. Valores de lote altos têm amostragem de quantidades. Uma falta pode refletir os limites da busca. A função `validate_plan` reconstrói cada plano a partir de fontes e volumes antes da devolução.

Os ciclos usam um adaptador mais restrito. Ele recebe reais, uma remessa por fornecedor e ofertas elegíveis únicas por CNPJ e SKU. O ciclo prioriza a cobertura integral e bloqueia o orçamento excedido. O simulador avulso permite avaliar uma compra parcial dentro do teto e comparar cenários. A simulação não libera pedido ou exportação.

## Verificação e reversão

Em `procurement-intelligence`, execute `./.venv/Scripts/python.exe -m pytest -q tests/test_planning.py`. A integração usa SQLite descartável. O pacote não cria tabelas. Para reverter, retire as rotas e os consumidores de `app.planning` na mesma versão do fluxo de ciclos, preservando leituras, políticas e revisões históricas.
