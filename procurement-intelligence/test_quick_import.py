"""Teste rápido de imports."""
print("Iniciando testes...")

try:
    from app.agents.tools.sourcing import SOURCING_TOOLS
    print(f"✅ SOURCING_TOOLS: {len(SOURCING_TOOLS)} ferramentas")
    for tool in SOURCING_TOOLS:
        print(f"  - {tool.name}")
except Exception as e:
    print(f"❌ Erro: {e}")
    import traceback
    traceback.print_exc()
