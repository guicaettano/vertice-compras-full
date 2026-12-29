# Procurement Intelligence

API local para comparar cotações em PDF, formar um catálogo mestre e registrar as decisões de compras. Cada oferta conserva descrição, células, página, linha e arquivo original. O catálogo reúne aliases e preços observados em cotações.

## Instalação

Use Python 3.11 ou superior. Se o PowerShell estiver em `C:\procurement`, entre na pasta do projeto antes de criar e usar o ambiente virtual.

```powershell
Set-Location C:\procurement\procurement-intelligence
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --log-level info
```

No Linux ou macOS, use `.venv/bin/python` nos mesmos comandos. Abra o [painel de cotações](http://127.0.0.1:8000) para enviar PDFs, abrir lotes anteriores, conferir ofertas, revisar pares e baixar o Excel. A [documentação interativa da API](http://127.0.0.1:8000/docs) continua disponível em `/docs`. A API é voltada para uso local e usa o nome de operador informado no payload de revisão. O SQLite fica em `data/procurement.db`. Para usar PostgreSQL, defina `PROCUREMENT_DATABASE_URL` com uma URL no formato `postgresql+psycopg://`. O driver é instalado com as outras dependências. Execute as mesmas migrations do SQLite.

Com Docker Desktop ou Docker Engine em execução:

```bash
docker compose up --build
```

O Compose aplica as migrations e publica a API em `127.0.0.1:8000`. O pipeline executa as etapas de forma síncrona. A imagem usa PyTorch para CPU.

## Reposições

Após executar `alembic upgrade head`, abra o [Agente de cotação](http://127.0.0.1:8000/reposicoes) pelo painel. Registre a loja e cole a lista de peças no formato `quantidade descrição`, indicando marca e referência ou EAN.

Cadastre os fornecedores pelo CNPJ do estabelecimento. Em **Iniciar rodada de cotação**, selecione até dez fornecedores, um prazo para as respostas e as condições adicionais a consultar. O agente prepara uma solicitação com a lista original para cada fornecedor. Copie e envie pelo canal habitual e registre o envio no painel. Se o prazo tiver passado na hora da cópia, a solicitação pede uma previsão de resposta ao fornecedor. Ao abrir ou atualizar a reposição, o agente sugere uma cobrança para os envios sem resposta após o prazo. Quando o envio é registrado depois do prazo, a cobrança fica disponível 24 horas após o registro do envio.

Registre cada resposta em **Registrar cotação em PDF** ou **Registrar sem oferta**. Os PDFs devem ser pesquisáveis e identificar o CNPJ do estabelecimento emissor em cada página com ofertas, com um rótulo explícito como `CNPJ do fornecedor` ou `CNPJ do emitente`. O painel confere o número e registra todas as páginas com ofertas verificadas. Durante a rodada, complemente ou corrija uma resposta com o motivo. Em uma substituição, os PDFs anteriores continuam disponíveis no histórico como arquivados. A rodada aceita até dez PDFs vigentes somando até 50 MB e 1.500 linhas cotadas.

Quando todas as respostas forem registradas, o agente monta a proposta e destaca as pendências. Use **Encerrar com respostas faltando** para decidir com as cotações disponíveis, informando o motivo. O painel e a cópia de cada proposta mostram os fornecedores que ficaram sem retorno. O histórico também distingue as ações do agente dos registros da operação. Se nenhuma cotação chegar, abra outra rodada. Se chegarem cotações sem itens elegíveis, confira as pendências e reabra a cotação para começar outra rodada.

Reposições conduzidas pelo fluxo manual podem usar **Preparar proposta** quando ainda não tiverem uma rodada do agente. Em ambos os fluxos, peças do mesmo fornecedor que aparecem com identidade técnica ligada e chaves de estoque diferentes ficam pendentes até a conferência do saldo.

**Copiar proposta** inclui a referência que a loja precisa informar ao aprovar. O valor da proposta é o subtotal cotado das peças. Confira frete, impostos, mínimo, validade, estoque e prazo. Registre a referência recebida, o aprovador da loja e as condições, incluindo valor e prazo. A aprovação cobre as linhas elegíveis daquela versão. As pendências ficam fora da compra. Se as condições mudarem antes da confirmação dos pedidos, invalide a aprovação com o motivo, gere outra proposta e registre uma nova aprovação.

Registre a confirmação dos pedidos. Use **Registrar divergência** para identificar os pedidos afetados e **Registrar resolução** antes de concluir a entrega completa. Use **Registrar contato** para acompanhamento e entregas parciais. As migrations `0003` a `0005` guardam propostas, PDFs, vínculos por CNPJ, rodadas e histórico no banco. O downgrade de `0005` exige conexão com o banco e uma base sem rodadas ou evidências do agente.

Para uma proposta legada em **Proposta pronta**, gere outra proposta com prova do CNPJ do emissor. Se ela estiver **Aprovada**, invalide a aprovação, gere outra proposta e obtenha nova aprovação antes da confirmação. Se os pedidos já estiverem **Confirmados**, continue com os registros de divergência e entrega e consulte a evidência histórica.

Use o piloto exclusivamente por conexão direta no loopback, em `127.0.0.1`. A área de Reposições confere o endereço do cliente e o cabeçalho Host e rejeita cabeçalhos de encaminhamento. Alterações no navegador exigem a mesma origem local. Quando receber um aviso de atualização com formulários preenchidos, escolha **Atualizar nesta aba e manter rascunhos** para revisar e reaproveitar os campos e PDFs nas ações disponíveis. Rascunhos de ações que saíram do fluxo ficam abaixo do histórico para consulta. O aviso também oferece um link para consultar o estado em outra aba. Um proxy que se conecta localmente, reescreve o Host e remove os cabeçalhos de encaminhamento pode aparentar uma conexão local. A exposição por rede ou proxy requer autenticação e autorização. O operador e o aprovador são informados no registro.

## Compra rápida

Abra [Compra rápida](http://127.0.0.1:8000/compra-rapida). Cole uma linha por peça no formato `quantidade descrição` ou envie um PDF pesquisável com as colunas **Item**, **Qtd.** e **Descrição**, como o pedido digitalizado. Na descrição, inclua a marca e a referência do fabricante no final (por exemplo `2 Cabo de vela Uno Fire Bosch FX-20`) ou informe o EAN. Preencha um fornecedor por cotação. A ingestão reconhece tabelas pesquisáveis nos formatos já suportados pelo extrator de cotações.

O relatório agrupa o rascunho por fornecedor e arquivo. Cada linha mostra a quantidade na apresentação cotada, a descrição da oferta, o código, a página, o preço e as justificativas. O motor exige identidade e apresentação comprovadas. Em jogos, kits, pares, caixas ou outros agrupamentos, o conteúdo precisa estar documentado. Linhas sem evidência suficiente, com alternativas ambíguas ou com quantidade insuficiente ficam em pendências. A seleção usa o preço de venda cotado e exige conferência de estoque, validade, impostos e frete. O fluxo funciona sem migrations e usa PDFs temporários.

Para habilitar o resumo consultivo por IA, rode um modelo local com uma API compatível com Chat Completions e configure, no mesmo shell do Uvicorn:

```powershell
$env:PROCUREMENT_LLM_URL = 'http://127.0.0.1:11434/v1'
$env:PROCUREMENT_LLM_MODEL = '<nome do modelo instalado localmente>'
```

O resumo recebe contagens e motivos de pendência. As recomendações continuam disponíveis se o modelo estiver desativado ou indisponível. A API da compra rápida também recebe esses dados por `POST /api/compra-rapida` em multipart, com `pedido` ou `pedido_pdf`, e os campos repetidos `cotacoes` e `fornecedores` na mesma ordem.

## Product Matching Engine

O catálogo de matching tem tabelas próprias para produtos, termos indexados e comparações revisáveis. A migration `0002` adiciona essas tabelas ao SQLite ou PostgreSQL. As cotações, o catálogo canônico e o planejamento de compras continuam acessíveis pelo painel e pelas rotas de cotações. Para levar uma oferta do painel para o novo catálogo, envie seu `quote_item_id` em `POST /products`.

Use o [Swagger local](http://127.0.0.1:8000/docs) para exercitar as rotas.

- `POST /products` cadastra um produto. Informe `supplier_id` de um fornecedor existente, `supplier_sku` e `description`. Preencha EAN, fabricante, referência, aplicações, atributos técnicos e apresentação de venda quando disponíveis. `alternate_codes` contém aliases do próprio fabricante. `cross_references` aceita objetos com `manufacturer` e `code` de peças referenciadas. O mesmo fornecedor e SKU com o mesmo conteúdo retorna o registro existente.
- `POST /matching/search` recebe `{"product_id":"<id>","limit":20}`. Recupera candidatos de outros fornecedores por índice invertido de EAN, referências, aplicações, categoria e termos da descrição. Com embeddings locais ativados, usa similaridade semântica para pontuar a janela recuperada. Equivalências confirmadas reaparecem na busca e recusas mantêm o estado de revisão. Os demais resultados de busca são prévias.
- `POST /matching/compare` recebe `{"product_a_id":"<id>","product_b_id":"<id>"}`, calcula e grava score, evidências, conflitos e decisão. A ordem dos dois IDs é indiferente.
- `GET /matching/{id}` consulta a comparação gravada. `POST /matching/{id}/review` recebe `{"match_type":"EQUIVALENT","reviewer":"comprador","reason":"Substituição validada no catálogo de aplicação"}`. O revisor também pode informar `SIMILAR`, `NOT_MATCH` ou confirmar uma identidade demonstrada com `EXACT_MATCH`. O histórico de auditoria mantém o parecer do motor e a justificativa humana.
- `GET /matching/metrics` mostra precision, recall, F1, taxa de falsos positivos, cobertura automática, totais da matriz de confusão e accuracy por categoria. As métricas de acerto usam somente pares revisados e comparam o resultado automático anterior ao feedback com o rótulo humano. `EXACT_MATCH` e `EQUIVALENT` são positivos. A cobertura divide aprovações automáticas por comparações persistidas. Com denominador zero, o resultado é `null`. A avaliação reflete os pares revisados, então use uma amostra representativa para validar a meta de 98% de precisão.

O motor normaliza códigos, abreviações e unidades e mantém o texto original. Reutiliza RapidFuzz, as regras de referência, a extração de atributos e, quando disponível, o classificador LightGBM. O score vai de 0 a 100. Identidade por EAN ou marca e referência fornece a evidência mais forte. Conflitos críticos bloqueiam aprovação qualquer que seja o score. `EXACT_MATCH` representa identidade, `EQUIVALENT` requer confirmação humana, `SIMILAR` indica uma relação a conferir, `NOT_MATCH` sinaliza incompatibilidade técnica e `UNKNOWN` indica evidência insuficiente. A aprovação automática a partir de 98 exige identidade e atributos críticos comparáveis. A partir de 90, evidência suficiente pode levar à revisão.

Configure os pesos e limiares com um JSON em `PROCUREMENT_PRODUCT_MATCH_POLICY`, por exemplo `{"automatic_threshold":99,"review_threshold":92,"lexical_weight":40}`. Campos omitidos usam os padrões. A política do catálogo é registrada junto com cada avaliação.

O motor preserva o campo e o valor bruto de `technical_attributes` e registra o valor canônico, a origem e a regra aplicada em `matching_evidence.attribute_normalization`. Para material, `inox`, `aço inox` e `aço inoxidável` usam o mesmo valor canônico. Adicione variantes do vocabulário técnico revisado com `PROCUREMENT_PRODUCT_ATTRIBUTE_SYNONYMS`, por exemplo `{"material":{"stainless steel":"inox"}}`. O mapeamento opera sobre o valor completo e preserva classes como `inox 304` e `inox 316`. A configuração rejeita aliases fora dos grupos revisados.

## Processar duas cotações

No painel, abra **Lista de compra**, escolha as peças do lote e informe a quantidade de cada apresentação de venda. **Comparar e gerar rascunho** mostra as ofertas elegíveis e agrupa os itens de menor preço por fornecedor. O frete da cotação é exibido separadamente para conferência.

Em **Pares manuais**, marque as caixas das linhas que você quer incluir no PDF. Use **Combinar outras ofertas** para marcar uma oferta de cada fornecedor quando um par ainda não aparece na tabela. O painel salva a seleção por lote neste navegador e exporta as referências, preços, aplicações e páginas dos PDFs de origem.

Em **Grafo de conhecimento**, busque uma oferta do lote e siga as conexões com o fornecedor, o item do catálogo, as outras ofertas da mesma identidade e as alternativas por aplicação. Os pares em revisão aparecem em uma lista expansível. Selecione uma oferta conectada para continuar a navegação.

No grafo, **Catálogo ERP** usa a conta do Estoque Operator para consultar o catálogo sincronizado no Supabase. Configure a URL e a chave pública via `PROCUREMENT_ERP_SUPABASE_URL` e `PROCUREMENT_ERP_SUPABASE_PUBLIC_KEY` (ou em `.erp-local.json`, nos campos `erp_supabase_url` e `erp_supabase_public_key`). A sessão fica em memória até recarregar a página. O Supabase aplica suas regras de acesso às lojas. A busca usa EAN ou referência e mostra o estoque, o custo cadastrado e a data da última sincronização como evidência para revisão.

```powershell
$api = 'http://127.0.0.1:8000'
$lote = curl.exe -sS --fail -F 'arquivos=@fornecedor-a.pdf' -F 'arquivos=@fornecedor-b.pdf' "$api/cotacoes/upload" | ConvertFrom-Json
curl.exe -sS --fail -X POST "$api/cotacoes/$($lote.id)/processar"
curl.exe -sS --fail "$api/cotacoes/$($lote.id)/resultado"
curl.exe -sS --fail "$api/relatorios/$($lote.id)/excel" -o comparacao.xlsx
```

- `GET /cotacoes/{lote}` retorna documentos, condições comerciais, status, texto de origem e avisos. `/itens` retorna as linhas normalizadas. `/correspondencias?pendentes=true` lista pares ainda em revisão.
- `POST /cotacoes/{documento}/mapeamento` aceita `perfil`, `colunas` com índices a partir de zero e `primeiras_linhas` para pular o cabeçalho de cada tabela. Também aceita `fornecedor_id`, `termos` e `correcoes` com chaves `página:linha`. Exemplo de correção após confirmação do fornecedor: `{"correcoes":{"1:4":{"unidade":"UN"}}}`. A descrição e as células originais permanecem nos dados de auditoria. Faça correções de extração antes de vincular ou revisar as ofertas.
- `POST /matching/{id}/revisar` aceita `aprovar`, `rejeitar` ou `criar_canonico`. Para criar, informe o `item_id` selecionado no par. Informe `revisado_por` e registre a evidência em `nota`. Um conflito explícito de especificação ou embalagem precisa ser resolvido na fonte antes de uma aprovação.
- `POST /itens-canonicos` promove uma oferta. `GET /itens-canonicos` retorna aliases e estatísticas de preço por fornecedor, unidade e moeda. `GET /itens-canonicos/{id}/historico` lista as observações de preço. `POST /itens-canonicos/{id}/fundir` registra a origem, o operador e o motivo.
- `POST /fornecedores`, `POST /fornecedores/{id}` e `GET /fornecedores` mantêm o cadastro. O upload reutiliza o cadastro pelo nome normalizado ou registra o nome identificado.

Veja os corpos JSON em [examples/payloads.json](examples/payloads.json).

## Extração, identidade e preço

- O extrator usa tabelas do pdfplumber, tenta a estratégia de texto quando aplicável e recorre ao Camelot (lattice e stream). Os perfis JSON de Real Duas Rodas e Pellegrino ilustram mapeamento de cabeçalhos e recuperação de células pelas coordenadas. PDFs compostos por imagem precisam de uma camada de texto para esse fluxo.
- O matching usa referência do fabricante com marca, EAN/GTIN, código interno e aliases identificados com o fornecedor. RapidFuzz calcula os top 20 candidatos por fornecedor usando corte inicial de 70. O pipeline registra escores, atributos e conflitos. Embeddings e LightGBM complementam as regras quando configurados.
- Um par precisa de escore igual ou superior a 0,95 e de atributos críticos compatíveis para vínculo automático. Escores a partir de 0,70 requerem revisão quando o vínculo automático não é possível. Abaixo desse limiar a evidência é insuficiente. O sistema verifica conflitos com todos os integrantes do grupo canônico.
- O preço de venda é dividido pelo conteúdo declarado por unidade de venda. Uma caixa com 12 por R$ 120,00 equivale a R$ 10,00 por unidade. Um saco de 50 kg por R$ 32,90 equivale a R$ 0,658/kg. Quantidade pedida é registrada separadamente do conteúdo da embalagem.
- A API serializa valores decimais como strings para preservar a precisão. No Excel, os preços são células numéricas.
- O custo unitário completo é usado quando todos os participantes têm ajustes suficientes de frete, imposto e desconto. Frete global sem rateio fica registrado nas condições comerciais. Quando faltam ajustes, o resultado identifica a base como preço unitário anunciado. O desempate usa preço unitário, prazo em dias e prazo de pagamento comparável. A economia toma como referência o segundo fornecedor elegível.
- O histórico representa **preços cotados**. Uma compra efetiva, aceitação de condições, estoque garantido ou alocação entre filiais depende de conferência do comprador.

## Treinar e atualizar o modelo

Decisões de revisão são gravadas como pares rotulados no SQLite. É possível importar pares em `data/training_pairs.csv` com as colunas `item_a,item_b,target`. Os itens são JSON do esquema `ItemData` retornado em `dados` pela API. Use `1` para itens equivalentes e `0` para produtos diferentes.

```powershell
.\.venv\Scripts\python.exe -m app.ml.train_model
```

O endpoint `POST /ml/treinar` também publica o artefato em `data/models/matcher.json` e retorna métricas de avaliação. O treino exige exemplos das duas classes em grupos independentes. Após publicar, um novo processamento reavalia pares pendentes ou abaixo do limiar e mantém as decisões humanas. A versão do modelo acompanha a auditoria.

Para usar embeddings multilíngues no ambiente local, instale `requirements-embeddings.txt` com `python -m pip install -r requirements-embeddings.txt` usando o Python do ambiente virtual. Configure `PROCUREMENT_EMBEDDINGS=true` antes de treinar e servir. O modelo padrão é `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`. No primeiro uso, tenha acesso ao repositório do modelo ou configure `PROCUREMENT_EMBEDDING_MODEL` com um diretório local. Use a mesma configuração durante treino e inferência.

A assistência por LLM é opcional. Com `OPENAI_API_KEY` no ambiente do servidor, o padrão é `gpt-6.1-terra` com raciocínio médio na OpenAI. Para outro provedor, configure `PROCUREMENT_LLM_URL` com uma base compatível com Chat Completions, `PROCUREMENT_LLM_MODEL` e, quando aplicável, `PROCUREMENT_LLM_API_KEY`. O provedor configurado recebe trechos necessários ao parecer. As respostas passam por validação Pydantic e são tratadas como sugestões. Sugestões de extração aparecem na auditoria. Pareceres aparecem nos pares em revisão. Para explicações assistidas de recomendações, use `/resultado?explicar=true`. O arquivo `.env.example` ilustra as opções. Para execução direta, exporte as variáveis no shell ou passe um arquivo de ambiente ao Uvicorn.

## Testes e demonstração

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m examples.seed
```

O seed usa dois PDFs fictícios, gera um lote descartável e grava [o Excel de exemplo](examples/relatorio-exemplo.xlsx). Passe `--persistir` para gravar o lote no banco configurado e `--saida` para escolher o caminho do Excel. As abas Resultado, Comparação por item, Revisão humana e Auditoria são exportações do estado do lote naquele momento.

