"""Testa imports críticos dos agentes."""
import sys
sys.path.insert(0, r'c:\procurement\procurement-intelligence')

try:
    print("Testando import do main...")
    from app.main import app
    print("✅ app.main: OK")
except Exception as e:
    print(f"❌ app.main: {e}")

try:
    print("\nTestando import do coordenador...")
    from app.agents.coordinator import execute_agent
    print("✅ app.agents.coordinator: OK")
except Exception as e:
    print(f"❌ app.agents.coordinator: {e}")

try:
    print("\nTestando import das ferramentas de cotação...")
    from app.agents.tools.sourcing import SOURCING_TOOLS
    print(f"✅ app.agents.tools.sourcing: OK ({len(SOURCING_TOOLS)} ferramentas)")
except Exception as e:
    print(f"❌ app.agents.tools.sourcing: {e}")

try:
    print("\nTestando import do extrator PDF...")
    from app.ingestion.pdf_extractor import extract
    print("✅ app.ingestion.pdf_extractor: OK")
except Exception as e:
    print(f"❌ app.ingestion.pdf_extractor: {e}")

print("\n" + "="*60)
print("TESTE DE IMPORTS CONCLUÍDO")
