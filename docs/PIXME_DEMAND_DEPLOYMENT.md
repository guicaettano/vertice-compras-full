# Análise de Demanda no Pixme

O Pixme abre `/compras?aba=vendas` no Vértice e transmite o token de usuário do Supabase ao iframe por `postMessage`, com o destino limitado à origem do Vértice configurada no Pixme. O iframe verifica a origem e a janela remetente e mantém o token em memória. Antes de cada consulta, envio e leitura do resultado, a função da Netlify valida a sessão no Supabase, confere o proprietário cadastrado na configuração do Vértice e confirma o vínculo atual em `public.stores.owner_id`. Uma transferência de loja exige atualizar a configuração do Vértice.

## Netlify

- Configure `PIXME_FRAME_ORIGIN=https://usepixme.netlify.app` no escopo **Builds**. Esse é o padrão no build da Netlify.
- Configure `PIXME_SUPABASE_URL`, `PIXME_SUPABASE_PUBLIC_KEY`, `PIXME_PROCUREMENT_STORES`, `PROCUREMENT_API_URL` e `PROCUREMENT_DEMAND_SERVICE_TOKEN` no escopo **Functions**. Use a chave pública do projeto Supabase do Pixme e copie o mapeamento confirmado de [.env.example](../.env.example). A URL da API é uma origem HTTPS.
- Após publicar, faça um GET em `/compras?aba=vendas`. A resposta deve ter `Content-Security-Policy: frame-ancestors https://usepixme.netlify.app` e nenhum `X-Frame-Options`. Confira também `/compras` e `/compras?aba=vendas&legado=1`, que devem restringir o iframe à própria origem. Ajuste eventuais cabeçalhos adicionais na camada que os injeta.

## FastAPI

Hospede o processo com TLS na borda, armazenamento persistente e `PROCUREMENT_DEMAND_SERVICE_ONLY=true`. Configure o mesmo segredo de serviço da Netlify em `PROCUREMENT_DEMAND_SERVICE_TOKEN`. Execute `alembic upgrade head` antes de iniciar o processo. A API enfileira a análise no banco, e a mesma aplicação processa a fila. As consultas do iframe acompanham o estado da análise em requisições curtas.

- O estoque e as vendas sincronizadas do CCI usam o Supabase do Estoque Operator. Monte o arquivo de segredos indicado por `PROCUREMENT_ERP_SOURCE_ENV_FILE` e verifique a leitura a partir do host FastAPI.
- Para demanda pelo CCI direto, o host precisa do Node.js, do conector compilado com suas dependências, do arquivo Firebird indicado por `PROCUREMENT_CCI_ENV_FILE` e de uma rota privada até o Firebird. Sem essa configuração, a demanda do CCI usa a origem sincronizada quando disponível.
- O TagPlus precisa de token da loja com escopos `read:produtos` e `read:vendas`, conforme a [configuração do Vértice](../README.md). Confirme a validade e a capacidade de leitura do host da API.

## Homologação

Defina `VITE_PROCUREMENT_DEMAND_URL=https://vertice-compras.netlify.app/compras?aba=vendas` no Pixme e publique o frontend do Pixme com a integração de sessão. Abra **Análise de Demanda** como proprietário. Consulte estoque e vendas, envie uma análise e confira seu resultado. Repita com uma conta sem vínculo com a loja e verifique a recusa HTTP 403 na consulta direta. Confira a recusa HTTP 401 sem sessão e confirme que uma origem alheia ao Pixme não carrega o iframe. O ambiente local continua usando o FastAPI em `127.0.0.1:8000`.
