# Procurement Intelligence

## Missão e arquitetura

Compare cotações de autopeças e motopeças e ajude o comprador a decidir com evidências rastreáveis. Preserve a diferença entre identidade da peça, alternativa por aplicação e comparabilidade comercial da oferta.

- `procurement-intelligence/` contém a API FastAPI e o painel em HTML, CSS e JavaScript. SQLAlchemy e Alembic gerenciam a persistência em SQLite ou PostgreSQL.
- `procurement-intelligence/app/ingestion/` e `app/normalization/` extraem os PDFs e normalizam os dados, preservando a origem. O pipeline de cotações em `app/pipeline.py` integra regras de identidade, catálogo canônico, revisão e comparação de preços.
- `app/matching/` contém a recuperação indexada, normalização, regras técnicas, scoring e avaliação do catálogo de produtos. RapidFuzz, o classificador LightGBM e os embeddings opcionais fornecem sinais adicionais. O resultado preserva evidências e bloqueios.
- `app/review/`, `app/catalog/` e `app/pricing/` tratam decisões humanas, catálogo e compras. A consulta ao catálogo ERP usa a integração Supabase existente. Testes pytest vivem em `procurement-intelligence/tests/` e o gabarito sintético da rodada 2 está em `procurement-intelligence/examples/evaluate_matching_round2.py`.
- A raiz também contém o frontend Next.js Vértice Compras e scripts Python próprios. Identifique a superfície afetada antes de editar.

## Papéis e permissões

- **Product Owner** define a tarefa e os critérios. Autoriza mudanças em dados de referência e, separadamente, qualquer merge ou deploy.
- **Engineer** (`.codex/agents/engineer.toml`) implementa, testa e corrige. Documenta decisões, limitações e compatibilidade. A sessão de implementação precisa de acesso de escrita ao workspace. O Engineer não aprova o próprio trabalho.
- **Reviewer** (`.codex/agents/reviewer.toml`) lê a alteração em um contexto independente, verifica evidências e entrega `VERDICT`, `FINDINGS` e `TEST RESULTS`. O Reviewer trabalha com o sandbox da sessão em somente leitura, sem elevação ou ferramentas externas de escrita. O arquivo do agente define instruções e reduz capacidades, enquanto o runtime aplica o sandbox da sessão pai.

## Fluxo de trabalho

1. O Product Owner define escopo e aceitação. Abra o Codex na raiz `C:\procurement` e peça ao agente `engineer` para implementar a tarefa em uma sessão com escrita no workspace.
2. O Engineer testa e entrega o diff ou a lista de arquivos e referências à versão revisável, comandos, resultados, riscos e pendências.
3. Abra uma sessão independente em modo **somente leitura**, no mesmo workspace, e peça ao agente `reviewer` para revisar aquele diff ou versão. No CLI, inicie com `codex -C C:\procurement -s read-only -a never`. No app, selecione somente leitura na sessão pai antes de delegar. Evite entregar conclusões prontas ao Reviewer. Se o ambiente impedir testes sem escrita, registre o que ficou sem verificação.
4. Para `CHANGES_REQUESTED` ou `REJECTED`, devolva os findings ao Engineer. Ele corrige e executa novamente as verificações. O Reviewer reinspeciona a versão atualizada e emite novo parecer.
5. Entregue ao Product Owner as mudanças, resultados de testes, verdict, riscos residuais e limitações. Merge e deploy exigem sua autorização explícita. O ciclo é coordenado pelas sessões e pelos handoffs, sem execução automática.

## Regras e critérios de qualidade

- Preserve contratos, dados históricos, evidências originais e decisões humanas. Verifique idempotência, consistência do catálogo e migrações.
- Priorize evitar falsos positivos automáticos. Analise falsos negativos, família e identidade, posição, unidade, embalagem, quantidade por embalagem, medidas, material, aplicação, recuperação dos candidatos e coerência do score. Similaridade textual sozinha é insuficiente para equivalência comercial. Conflitos críticos bloqueiam a aprovação.
- Altere dados de referência e gabaritos somente mediante autorização explícita. Ao mudar regras, rode o mesmo gabarito antes e depois e reporte as contagens e os denominadores. Separe precision, recall automático, cobertura automática, recall de candidatos e fila de revisão. Preserve os artefatos históricos e registre novos resultados à parte.
- A partir de `procurement-intelligence`, use `./.venv/Scripts/python.exe -m pytest -q` para a suíte e `./.venv/Scripts/python.exe -m examples.evaluate_matching_round2` para a avaliação sintética. Nos testes de integração, use um banco descartável. Na revisão em somente leitura, execute apenas verificações compatíveis com o sandbox e registre limitações.
- Uma suíte verde é uma evidência parcial. O Reviewer deve conferir o diff, os caminhos normais de execução e a cobertura dos casos negativos, ambíguos e de regressão antes de aprovar.

### Benchmarks históricos

- **Round 1** tem 10 pares sintéticos, com os dois PDFs em `procurement-intelligence/output/pdf/`.
- **Round 2 original** tem 144 pares, 84 compatíveis e 60 incompatíveis. Das 48 aprovações automáticas, 48 estavam corretas, com precision de 100%, recall automático de 57,1%, recall de candidatos de 96,4% no Top 10 e de 100% no Top 20.
- **Round 2 corrigida** preserva os mesmos 144 rótulos. Ela registrou 60 acertos automáticos, zero falsos positivos e os 60 incompatíveis bloqueados. O relatório e as duas execuções estão em `procurement-intelligence/output/round2/`. Empates podem alterar o Top 10 entre execuções.
- Esses benchmarks medem comportamento em gabaritos sintéticos. Qualquer afirmação de desempenho em produção exige avaliação representativa com dados reais rotulados.
