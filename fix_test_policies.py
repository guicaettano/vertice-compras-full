"""Script para corrigir políticas nos testes."""
import re
from pathlib import Path

# Template de política correta
CORRECT_POLICY = '''StorePolicySchema(
            loja_id="rr-motos",
            cobertura_desejada_dias=30,
            estoque_seguranca_dias=7,
            janela_vendas_dias=30,
            prazo_padrao_dias=5,
            orcamento_centavos={orcamento},
            meta_fornecedores_por_item=3,
            tolerancia_aumento_bps=1000,
            revisar_excesso_embalagem=True,
            limites_autonomia=AutonomyLimits(),
            permissoes_agentes=AgentPermissions({permissions}),
        )'''

test_files = [
    Path("c:/procurement/procurement-intelligence/tests/test_guardrails.py"),
]

for test_file in test_files:
    print(f"Processing {test_file.name}...")
    content = test_file.read_text(encoding="utf-8")
    
    # Substituir as outras duas ocorrências que ainda estão incorretas
    # (já corrigimos 3 manualmente)
    
    # Pattern para encontrar StorePolicySchema com campos antigos
    old_pattern = r'StorePolicySchema\([^)]+permitir_envio_externo[^)]+\)'
    
    matches = list(re.finditer(old_pattern, content, re.DOTALL))
    print(f"Found {len(matches)} old-style policies")
    
    if len(matches) > 0:
        print(f"Need to fix remaining policies in {test_file.name}")
        print("Run manual corrections for remaining instances")

print("Done!")
