from datetime import datetime, timedelta, timezone

from app.agents.memory.product_links import find_product_links, record_product_link, revoke_product_link
from app.agents.memory.purchase_history import list_purchase_memory, record_purchase_memory
from app.config import Settings
from app.models.database import Database
from app.models.entities import Base
from app.workflows.purchase_cycle import CycleInput, create_cycle


def test_memory_preserves_decisions_and_scope_across_transactions(tmp_path):
    settings = Settings(data_dir=tmp_path)
    db = Database(settings)
    Base.metadata.create_all(db.engine)
    store, other = "rr-motos", "rr-autopecas"
    cnpj = "04252011000110"
    sku = "ABC"

    with db.transaction(write=True) as session:
        first = create_cycle(
            session, CycleInput(loja_id=store, autor="Teste", linhas=[{
                "sku": sku, "descricao": "Peça sintética", "unidade": "UN", "saldo": 0, "alvo": 2,
            }]), "task02-memory-first",
        ).id
        second = create_cycle(
            session, CycleInput(loja_id=store, autor="Teste", linhas=[{
                "sku": sku, "descricao": "Peça sintética", "unidade": "UN", "saldo": 0, "alvo": 3,
            }]), "task02-memory-second",
        ).id
        fields = {
            "loja_id": store, "sku_interno": sku, "fornecedor_cnpj": cnpj,
            "autor": "Comprador", "origem": "revisao_humana", "decisao_humana": "confirmada",
        }
        confirmed = record_product_link(
            session, **fields, tipo_relacao="mesma_peca", escopo="loja",
            codigo_externo="F-1", referencia="REF-1", unidade="UN", embalagem=1,
        )
        alternative = record_product_link(
            session, **fields, tipo_relacao="alternativa", escopo="loja", ciclo_id=first, codigo_externo="F-2",
        )
        rejected = record_product_link(
            session, **fields, tipo_relacao="rejeitado", escopo="loja",
            codigo_externo="F-3", motivo_rejeicao="Posição traseira",
        )
        expired = record_product_link(
            session, **fields, tipo_relacao="mesma_peca", escopo="loja", codigo_externo="F-4",
            validade_ate=datetime.now(timezone.utc) - timedelta(days=1),
        )
        quote = record_purchase_memory(
            session, loja_id=store, sku_interno=sku, fornecedor_cnpj=cnpj, ciclo_id=first,
            tipo_registro="cotado", origem="arquivo", valor_unitario_centavos=495, unidade="UN",
        )
    db.engine.dispose()
    db = Database(settings)
    with db.transaction() as session:
        first_links = find_product_links(session, loja_id=store, sku_interno=sku, ciclo_id=first)
        assert {row["id"] for row in first_links} == {confirmed["id"], rejected["id"], alternative["id"]}
        assert alternative["escopo"] == "pontual"
        second_links = find_product_links(session, loja_id=store, sku_interno=sku, ciclo_id=second)
        assert {row["codigo_externo"] for row in second_links} == {"F-1", "F-3"}
        assert any(row["motivo_rejeicao"] == "Posição traseira" for row in second_links)
        assert {row["id"] for row in find_product_links(
            session, loja_id=store, incluir_expirados=True,
        )} == {confirmed["id"], rejected["id"], alternative["id"], expired["id"]}
        assert not find_product_links(session, loja_id=other, sku_interno=sku)
        for conflict in ("embalagem_alterada", "referencia_alterada"):
            links = find_product_links(session, loja_id=store, sku_interno=sku, conflitos_atuais=[conflict])
            link = next(row for row in links if row["id"] == confirmed["id"])
            assert link["suspenso_por_conflito"] and link["conflitos_atuais"] == [conflict]
        history = list_purchase_memory(session, loja_id=store, sku_interno=sku, fornecedor_cnpj=cnpj)
        assert len(history) == 1
        assert history[0]["id"] == quote["id"] and history[0]["valor_unitario_centavos"] == 495
        assert not list_purchase_memory(session, loja_id=other, sku_interno=sku)
    with db.transaction(write=True) as session:
        assert revoke_product_link(session, loja_id=other, link_id=confirmed["id"], motivo="Incorreto") is None
        revoked = revoke_product_link(session, loja_id=store, link_id=confirmed["id"], motivo="Catálogo atualizado")
        assert revoked and not revoked["vigente"]
    with db.transaction() as session:
        assert {row["id"] for row in find_product_links(session, loja_id=store)} == {rejected["id"]}
