"""Revisão humana com histórico e rótulos de treinamento."""
from collections.abc import Sequence

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.catalog.canonical_item_service import link, promote
from app.matching.matcher_orchestrator import REVIEW, assess
from app.matching.rule_matcher import identifiers
from app.models.entities import Correspondence, Quote, QuoteItem, TrainingLabel
from app.models.schemas import ReviewInput
from app.normalization.attribute_extractor import extract_attributes
from app.storage.repositories import Conflict, audit, item_data, require


def confirm_presentation(session: Session, match: Correspondence, items: Sequence[QuoteItem],
                         presentation: str, user: str) -> None:
    """Registra o preço por embalagem completa em duas ofertas do lote."""
    a, b = map(item_data, items)
    if "referencia" not in identifiers(a, b):
        raise Conflict("A confirmação conjunta requer a mesma marca e referência do fabricante.")
    left = (a.unidade_padronizada, a.quantidade_por_embalagem)
    right = (b.unidade_padronizada, b.quantidade_por_embalagem)
    if a.embalagem == b.embalagem == presentation and None not in (*left, *right) and left != right:
        raise Conflict("O conteúdo declarado nas duas embalagens é diferente.")
    for row in items:
        quote = require(session, Quote, row.cotacao_id)
        if quote.lote_id != match.lote_id or row.item_canonico_id:
            raise Conflict("Confirme a apresentação apenas em ofertas deste lote ainda sem vínculo no catálogo.")
        item = item_data(row)
        if item.embalagem not in {None, "avulso", presentation}:
            raise Conflict("A apresentação escolhida diverge de uma embalagem já registrada.")
        raw = item.original
        key = f"{row.pagina}:{row.linha}"
        corrections = dict(quote.mapeamento.get("correcoes") or {})
        patch = {"unidade": presentation, "embalagem": presentation, "conteudo": f"1 {presentation}"}
        previous = corrections.get(key, {})
        corrections[key] = {**previous, **patch}
        updated = extract_attributes(raw.model_copy(update=corrections[key]))
        updated.original = raw
        row.dados = updated.model_dump(mode="json")
        quote.mapeamento = {**quote.mapeamento, "correcoes": corrections}
        audit(session, "APRESENTACAO_CONFIRMADA", {
            "item": row.id, "correspondencia": match.id, "anterior": previous, "confirmado": patch,
        }, match.lote_id, user)
    updated_a, updated_b = map(item_data, items)
    updated_match = assess(updated_a, updated_b)
    updated_match["evidencias"]["apresentacao_confirmada"] = presentation
    match.dados = jsonable_encoder(updated_match)


def review(session: Session, match: Correspondence, decision: ReviewInput) -> Correspondence:
    """Aplica uma decisão final e registra evidências na mesma transação."""
    if decision.apresentacao_confirmada and decision.decisao != "aprovar":
        raise ValueError("A confirmação de apresentação só pode acompanhar uma aprovação.")
    if match.decisao_humana == decision.decisao:
        return match
    if match.status != REVIEW:
        raise Conflict("A correspondência precisa estar pendente de revisão")
    a, b = require(session, QuoteItem, match.item_a_id), require(session, QuoteItem, match.item_b_id)
    same = decision.decisao == "aprovar"
    if same:
        if decision.apresentacao_confirmada:
            confirm_presentation(session, match, (a, b), decision.apresentacao_confirmada, decision.revisado_por)
        match.item_canonico_id = link(session, a, b, decision.revisado_por)
        match.status = "APROVADO"
    else:
        if a.item_canonico_id and a.item_canonico_id == b.item_canonico_id:
            raise Conflict("As ofertas já pertencem a um vínculo confirmado no catálogo")
        if decision.decisao == "criar_canonico":
            if decision.item_id not in {a.id, b.id}:
                raise ValueError("Informe em item_id qual das duas ofertas deseja promover")
            selected = a if decision.item_id == a.id else b
            match.item_canonico_id = promote(session, selected, user=decision.revisado_por).id
        match.status = "REJEITADO" if decision.decisao == "rejeitar" else "NOVO_CANONICO"
    match.revisado_por = decision.revisado_por
    match.decisao_humana = decision.decisao
    session.add(TrainingLabel(correspondencia_id=match.id, target=int(same), item_a=a.dados,
                              item_b=b.dados, usuario=decision.revisado_por))
    audit(session, match.status, {"correspondencia": match.id, "nota": decision.nota,
                                  "evidencias": match.dados["evidencias"]}, match.lote_id,
          decision.revisado_por, match.dados.get("versao_modelo"))
    return match

