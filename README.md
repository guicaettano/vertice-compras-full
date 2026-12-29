# Vértice Compras

Abra [Vértice Compras V1](http://127.0.0.1:3000/compras) para consultar as vendas das lojas. O painel também permite analisar necessidades, comparar arquivos de fornecedores e revisar pedidos. Veja o [escopo do MVP](docs/MVP_V1.md), o [manual](docs/MVP_V1_USER_GUIDE.md) e a [validação](docs/MVP_V1_VALIDATION.md). Os fluxos anteriores seguem documentados abaixo e o importador avulso pode ser aberto em `/compras?legado=1`.

O Vértice organiza a reposição de auto e motopeças para lojas e oficinas. A loja envia a lista, a equipe do Vértice prepara a proposta para aprovação e acompanha os pedidos até a entrega.

## Do estoque às listas de compra

Com a API e o Next.js locais ativos, abra [Planejar compras](http://127.0.0.1:3000/compras) e selecione **Analisar estoque**. Use **Analisar com dados de demonstração** para experimentar o fluxo com uma lista sintética.

Em **Compras → Demanda**, selecione **R&R Motos · CCI** ou **R&R Autopeças · TagPlus** e escolha a fonte de dados. Pela integração direta, o Vértice lê estoque e vendas do ERP e calcula a demanda conforme o período e a cobertura escolhidos. Revise as quantidades antes de abrir uma rodada e anexar as tabelas de preços dos fornecedores.

### Configurar o acesso direto aos ERPs

- **CCI:** no processo FastAPI, defina `PROCUREMENT_CCI_CONNECTOR_DIR` como a pasta do conector compilado que contém `dist/` e `PROCUREMENT_CCI_ENV_FILE` como o arquivo de configuração Firebird usado na instalação do conector. O backend precisa executar Node.js e alcançar o banco do CCI. Quando necessário, informe o caminho de `node.exe` em `PROCUREMENT_CCI_NODE_EXECUTABLE`.
- **TagPlus:** defina `PROCUREMENT_TAGPLUS_ACCESS_TOKEN` no processo FastAPI com um token dedicado à loja, com os escopos `read:produtos` e `read:vendas`. `PROCUREMENT_TAGPLUS_TOKEN_EXPIRES_AT` aceita a data de vencimento ISO 8601 com fuso. Renove o token na configuração do servidor quando expirar. [Documentação da API TagPlus](https://developers.tagplus.com.br/)
- Para reutilizar a conexão TagPlus existente, configure `PROCUREMENT_TAGPLUS_CREDENTIAL_SOURCE_ENV_FILE` com o arquivo servidor do Estoque Operator. A aba **Vendas** também aceita o arquivo configurado em `PROCUREMENT_ERP_SOURCE_ENV_FILE`. O Vértice usa `TAGPLUS_CLIENT_ID` e `TAGPLUS_CLIENT_SECRET` desse arquivo para renovar automaticamente a conexão da loja quando o token de acesso expira. Os novos tokens são gravados na conexão compartilhada no Supabase. Se o token de renovação expirar ou for revogado, a loja precisa autorizar a conexão novamente. [Validade e renovação dos tokens no TagPlus](https://ajuda.tagplus.com.br/pt-BR/articles/2912151-como-obter-os-tokens-de-acesso-da-api-tagplus-oauth-2-0)

A integração direta consulta os dados comerciais do ERP em modo somente leitura. A opção de usar o plano do Estoque Operator continua disponível com `PROCUREMENT_ERP_SOURCE_ENV_FILE` configurado, a migração `intelligent_restock_plan` aplicada à origem e um plano recente da loja.

### Reposição pelas vendas do mês

Selecione o mês e use **Analisar mês · Motos** ou **Analisar mês · Autopeças**. O coordenador consulta as ferramentas de vendas e catálogo, verifica os dados, consolida as vendas líquidas por produto e prepara a requisição. A regra inicial é comprar a diferença positiva entre as unidades líquidas vendidas no mês e o saldo atual. Para meses anteriores, o saldo continua sendo o atual. No mês corrente, o período termina no instante da consulta e não há projeção dos dias restantes. Datas seguem America/Bahia.

A análise inclui evidências, pendências e a trilha de execução, disponível em JSON. Este agente usa coordenação programada das ferramentas, sem um modelo de linguagem decidindo as ações. Dados incompletos ou falhas de conexão precisam aparecer no resultado antes de gerar a compra. A lista é uma sugestão de reposição. O cálculo não considera sazonalidade, prazo de entrega ou pedidos em trânsito.

O recorte é das vendas originadas no mês, com as devoluções conhecidas no instante da consulta. Uma devolução registrada depois pode mudar a análise de um mês anterior. Devoluções de vendas originadas em outros meses não entram nesse recorte. Marcadores sem quantidade ou significado suficientes geram pendências.

1. Importe o estoque em CSV UTF-8 ou XLSX (aba ativa). O agente de demanda gera a requisição (PR) apenas para saldos abaixo do alvo. O custo unitário de referência é opcional.
2. Anexe até dez tabelas de preço em reais e confira os nomes dos fornecedores. O limite é 10 MiB por arquivo, 40 MiB no conjunto incluindo estoque e 41 MiB para o corpo com o envelope multipart. O servidor verifica o limite do corpo antes da leitura multipart e os limites dos arquivos após separar os campos.
3. Clique em **Otimizar compra**. O agente de cotação aloca primeiro as ofertas mais baratas até esgotar o saldo de cada uma. A economia estimada compara apenas linhas completas com referência. O custo planejado inclui também alocações parciais. Frete, impostos adicionais e pedidos mínimos ficam fora do cálculo.
4. Confira pendências e baixe a PR e as listas individuais antes de sair. No Excel, use **Dados → De Texto/CSV**, selecione o separador ponto e vírgula, desative a detecção automática de tipos e, em **Transformar Dados**, confira se a coluna SKU está como **Texto** antes de carregar. Abrir o CSV com duplo clique pode remover zeros iniciais. O CSV antepõe apóstrofo a campos com risco de fórmula. **JSON original** preserva os códigos usados no cálculo, incluindo zeros e prefixos. A leitura remove espaços nas extremidades do SKU e da unidade antes da comparação e da exportação.

### Como identificar a mesma peça

Planilhas antigas podem continuar usando o SKU interno comum e a unidade. Quando a loja e o fornecedor usam códigos diferentes, deixe o código de cada um em sua própria coluna `sku`. Preencha nos dois arquivos a descrição, o EAN ou o par marca e referência do fabricante, a unidade, a embalagem e a quantidade por embalagem. Os modelos incluem também o campo de aplicação. No Excel, mantenha os identificadores em formato de texto.

A comparação de preço só recebe ofertas aceitas. Semelhança de descrição ou aplicação compartilhada, isoladamente, não comprovam identidade. Consulte **Ofertas fora da compra** para ver candidatos excluídos e a origem de cada linha. Corrija os dados na origem e importe novamente. As listas por fornecedor mostram o SKU interno e o código ofertado. O JSON inclui as evidências da decisão.

Os campos adicionais `categoria`, `material`, `posicao`, `lado`, `dimensoes`, `diametro`, `tensao` e `dentes` permitem detalhar a peça. Para SKUs diferentes, informe explicitamente `embalagem` e `quantidade_por_embalagem` nas duas tabelas. Por exemplo, para uma peça avulsa use **unidade** e **1**. O preço deve estar expresso na mesma unidade de venda.

O agente cria um índice temporário dos arquivos e aplica a normalização e a política de decisão do catálogo. A pontuação indica a força das evidências. Conflitos podem bloquear uma oferta mesmo com pontuação alta. A conferência mostra uma seleção de candidatos, sem gravar vínculos no catálogo. Grupos com mais de 200 candidatos por identificadores fortes exigem conferência. Divida importações que ultrapassem 100 mil pares em lotes, mantendo juntas as ofertas da mesma peça.

A busca por semelhança tem limite de candidatos e pode ignorar termos muito frequentes. Consulte os avisos do painel e o campo `busca_limitada` de cada item da PR no JSON. O reconhecimento de aplicações cobre parte dos modelos e intervalos de anos, sobretudo de motos. Confira a aplicação no catálogo do fabricante antes da compra. A comparação local usa as regras e a pontuação do motor de produtos sem carregar o classificador opcional ou embeddings.

O limite é a posição 20.001 da linha de origem, incluindo cabeçalho e linhas vazias. No CSV, conta a linha física inicial de cada registro, inclusive quando o campo ocupa várias linhas. Cada tabela pode ter até 128 colunas e cada XLSX até 100 MiB descompactados. Este fluxo calcula a proposta sem gravação de pedidos ou envio aos fornecedores.

O [agente de rodadas](procurement-intelligence/README.md) continua disponível em /agente. Ele prepara pedidos de cotação por fornecedor, acompanha respostas e gera uma proposta de compra quando a rodada termina. A equipe envia as mensagens e anexa os PDFs. A loja aprova a proposta antes da compra.

O agente funciona no painel local do Procurement Intelligence. Na página comercial ou no painel Next.js, use **Agente de cotação** para acessá-lo. A busca da Real Duas Rodas por planilha também está disponível no painel Next.js.

Para reabrir a prévia com o mesmo banco isolado de reposições, execute na raiz do projeto:

```powershell
Set-Location .\procurement-intelligence
$env:PROCUREMENT_DATA_DIR = 'C:\procurement\.cotacoes\piloto-vertice'
$env:PROCUREMENT_DATABASE_URL = 'sqlite:///C:/procurement/.cotacoes/piloto-vertice/procurement.db'
$env:PROCUREMENT_ERP_SOURCE_ENV_FILE = 'C:\estoque-operator\.env.local'
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Abra o [Agente de cotação](http://127.0.0.1:8000/reposicoes).

## Painel Vértice Compras

O painel Next.js oferece importação de Excel, progresso da consulta, fila de revisão, histórico local e exportação. A cotação de exemplo é exibida quando ainda não existem cotações importadas. Para executar na mesma máquina que o Edge:

```powershell
npm.cmd ci
npm.cmd run dev
```

Abra [Vértice Compras](http://127.0.0.1:3000) depois de preparar o ambiente Python descrito abaixo. Em **Nova cotação**, envie o Excel com as colunas `descrição` e `quantidade` na primeira linha da aba ativa. O importador aceita também `qtd` e `qtde`. Use a coluna opcional `código` para pesquisar e comparar pelo código exato do fornecedor. A janela do Edge solicita login quando necessário. Cada consulta percorre até cinco páginas de doze resultados por item.

As cotações e decisões do painel ficam em `.cotacoes`, e o perfil do navegador fica em `.sessao-loja`. O servidor escuta apenas no endereço local. Execute uma consulta por vez. Para uma compilação de produção local, use `npm.cmd run build` e `npm.cmd run start`.

O painel marca um item como elegível conforme código ou descrição, disponibilidade, quantidade mínima e preço válido. Quando a busca por descrição fica sem resultados, o agente tenta uma consulta mais ampla na primeira página. A faixa de preços dos candidatos aparece separada do subtotal da cotação. Quando a descrição diverge ou o estoque precisa de confirmação, o comprador pode revisar a oferta e registrar as conferências necessárias antes de aprovar. A decisão acompanha o Excel exportado.

## Plano e arquitetura

1. Ler a aba ativa do arquivo de entrada. Preservar o número da linha para que cada cotação possa ser conferida.
2. Pesquisar na sessão do comprador. O catálogo da Real Duas Rodas redirecionou uma sessão nova do Edge para o login durante a verificação.
3. Extrair ofertas em reais da página de resultados. Comparar descrições e disponibilidade antes de ordenar por preço.
4. Gravar o resultado e as evidências depois de cada linha. Encaminhar ambiguidades para revisão pelo comprador.

### O que foi possível verificar sobre a Didero

O HTML de login do aplicativo carrega Next.js e Turbopack. A análise estática de um módulo público identificou caminhos para fornecedores, pedidos de compra e conexões de e-mail. Registro REA `ev_f80fd8a4cfbe429dc8b3038bf9c27a0837aa5e8e18f2561af4a89a25e4bee96a`, SHA-256 do módulo `cee7382f09ae1a9848b6bfee3de8188c2de9b686d0432a82d3cb4cf67fa049fb`. [Aplicativo Didero](https://app2.didero.ai/) · [Módulo distribuído](https://app2.didero.ai/_next/static/chunks/13inzw0sah513.js)

A Didero relata que o fluxo da AGC reúne cotações de fornecedores para comparação. No caso Footprint, o fluxo transforma saídas do MRP em pedidos no Sage X3 e encaminha divergências ao comprador. A integração publicada para o Teams oferece ações sobre essas tarefas. As fontes sustentam uma arquitetura funcional com entrada, integração, comparação e tratamento de exceções. A divisão dos serviços no servidor, o banco de dados e os modelos usados em cada decisão permanecem desconhecidos. [AGC](https://www.didero.ai/case-studies/agc-chemicals) · [Footprint](https://www.didero.ai/case-studies/footprint) · [Integração Teams](https://marketplace.microsoft.com/en-us/product/wa200011120?tab=overview)

A decisão de projeto para esta versão foi manter a pesquisa, a comparação e a revisão em um único programa local. O agente lê o preço vigente, o estoque exibido, o código e a quantidade mínima diretamente dos resultados da Real Duas Rodas.

## Executar no Windows

Use Python 3.11 ou superior e Microsoft Edge ou Chrome instalado. Para preparar um ambiente novo, execute:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Na primeira linha da aba ativa, use os cabeçalhos `quantidade` (ou `qtd` ou `qtde`) e `descrição`. A quantidade deve ser inteira e positiva. Informe a descrição comercial completa, incluindo modelo, medida e embalagem. Cada quantidade se refere a uma unidade de venda daquela descrição. Por exemplo, quantidade 3 de uma descrição de caixa com 10 significa três caixas.

```powershell
.\.venv\Scripts\python.exe agente.py itens.xlsx --saida cotacao.xlsx
```

O agente abre um perfil de navegador local em `.sessao-loja`. Faça login diretamente na loja e pressione Enter no terminal quando o catálogo aparecer. O agente pesquisa pela rota observada no catálogo. Escolha um nome novo para cada arquivo de saída. Para usar Chrome, acrescente `--navegador chrome`.

### Configuração alternativa

Se a URL não contiver o termo pesquisado, configure `campo_busca` com o seletor CSS do campo da loja e `resultado` com o seletor de um elemento exclusivo dos resultados. Nesse modo o agente abre a página inicial para cada item, digita o termo e pressiona Enter. Como alternativa, use a chave `busca` com a URL de pesquisa observada e substitua o termo por `{termo}`.

Quando a página não publicar Product/Offer com preço em BRL, configure `cartao` para selecionar cada oferta e os campos relativos `nome`, `preco` e `link` para o título, o preço vigente por unidade de venda e o link do produto. O campo opcional `saldo` deve selecionar apenas a quantidade inteira disponível para venda. Salve as chaves com os seletores reais em um arquivo JSON UTF-8 e passe `--config loja.json`.

## Interpretar a saída

**Cotação** contém o resultado por linha, o preço, o subtotal, a URL e o horário. **Ofertas** registra os candidatos e os motivos para revisão. No catálogo real, a URL aponta para a consulta e o código identifica a oferta na página. O agente considera equivalentes títulos idênticos depois de normalizar maiúsculas, espaços e acentos. Pontuação, medidas e números permanecem significativos.

O menor subtotal considera somente as ofertas carregadas na primeira página e elegíveis para a quantidade solicitada. Para uma unidade, a indicação explícita de disponibilidade é suficiente. Para várias, o saldo precisa cobrir o pedido. A cotação respeita a quantidade mínima exibida. Quando o saldo é desconhecido ou o produto aparece em outra filial, o menor preço de descrição equivalente pode aparecer com a indicação **Revisar disponibilidade**. A cotação exclui frete, descontos aplicados no carrinho e ofertas de outras páginas. O fluxo termina na planilha.

### Revisão assistida por IA

Nos detalhes de um item pendente, **Comparar ofertas com IA** compara a descrição e o código do pedido com as ofertas que precisam de conferência de aplicação ou estoque. A primeira comparação usa LangChain com a API da OpenAI. O painel salva a análise por linha da cotação para consultas posteriores.

O servidor lê `OPENAI_API_KEY` do ambiente ou de `.env.local` na raiz do projeto. Copie `.env.example` para `.env.local`, preencha a chave e reinicie o servidor. O modelo padrão é `gpt-4.1-mini`. Use `PROCUREMENT_OPENAI_MODEL` para selecionar outro modelo compatível com Chat Completions e saída estruturada. Instale as dependências de `requirements.txt` no ambiente Python do projeto.

A comparação envia a descrição, o código e a quantidade do pedido e os dados de identificação e estoque das ofertas pendentes. A API cobra por uso. Se a chave estiver ausente ou a API falhar, o painel permite continuar a revisão manual.
