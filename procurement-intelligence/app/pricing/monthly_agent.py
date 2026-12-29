"""Coordena a leitura, conferência e preparação de uma PR mensal."""
import csv
import io
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from app.catalog.monthly_erp import (
    BAHIA, MonthWindow, SaleMovement, cci_sales, current_catalog, tagplus_client, tagplus_sales, tagplus_token,
)
from app.catalog.stock_erp import (
    ERPStore, ERPUnavailable, FIELDS, MAX_QUANTITY, STALE_AFTER, canonical_unit, catalog_cost, catalog_sku,
    catalog_unit, quantity, resolve_store, source_client, source_text, source_timestamp, typed_signature, validate_stock_csv,
)

MONTHLY_FIELDS = (*FIELDS[:6], "erp_external_id", "erp_provider", "mes_referencia", "vendas_liquidas", "sincronizado_em")


@dataclass
class MonthlyRun:
    store: ERPStore
    window: MonthWindow
    status: str = "concluido"
    csv_contents: str = ""
    items: list[dict] = field(default_factory=list)
    pending: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    net_sales: int = 0
    sold_skus: int = 0
    unidentified_sale_occurrences: int = 0
    non_product_discounts: int = 0

    @property
    def filename(self) -> str:
        return f"estoque-{self.store.alias}-{self.window.month}.csv"

    def event(self, step: str, status: str, message: str) -> None:
        self.events.append({"etapa": step, "status": status, "mensagem": message})

    def pendency(self, sku: str | None, reason: str, evidence: list[str], provenance: list[dict] | None = None) -> None:
        records = provenance or []
        self.pending.append({
            "sku": sku, "motivo": reason, "evidencias": evidence + proof_sample(records), "proveniencia": records,
        })

    def view(self) -> dict:
        return {
            "status": self.status, "csv": self.csv_contents,
            "origem": {
                "loja": self.store.alias, "nome": self.store.name, "provider": self.store.provider,
                "arquivo": self.filename, "mes": self.window.month, "timezone": BAHIA.key,
                "inicio": self.window.start.isoformat(), "fim_exclusivo": self.window.end.isoformat(),
                "mes_parcial": self.window.partial,
            },
            "resumo": {
                "vendas_liquidas": self.net_sales, "skus_vendidos": self.sold_skus,
                "skus_com_compra": sum(item["quantidade_a_comprar"] > 0 for item in self.items),
                "unidades_a_comprar": sum(item["quantidade_a_comprar"] for item in self.items),
                "pendencias": len(self.pending),
            },
            "itens": self.items, "pendencias": self.pending, "eventos": self.events, "avisos": self.warnings,
        }


def movement_proof(movement: SaleMovement, status: str) -> dict:
    return {
        "venda_id": movement.sale_id, "item_id": movement.line_id, "id_movimento": movement.key,
        "vendido_em": movement.sold_at.isoformat() if movement.sold_at else None,
        "unidade": canonical_unit(movement.unit), "quantidade": quantity(movement.quantity),
        "quantidade_devolvida": quantity(movement.partial_return), "status": status,
    }


def proof_sample(records: list[dict]) -> list[str]:
    if not records:
        return []
    references = [
        f"{row['venda_id'] or 'venda sem ID'}/{row['item_id'] or row['id_movimento'] or 'item sem ID'}"
        for row in records[:5]
    ]
    extra = f" e outros {len(records) - 5} registros" if len(records) > 5 else ""
    return [f"Identificadores venda/item — {', '.join(references)}{extra}."]


def aggregate_sales(run: MonthlyRun, movements: list[SaleMovement], *, allow_unverified_units=False) -> tuple[dict, set[str], int, int]:
    distinct: dict[str, SaleMovement] = {}
    unique: list[SaleMovement] = []
    conflicted = set()
    issues: Counter[tuple[str | None, str]] = Counter()
    provenance = defaultdict(list)
    duplicates = 0
    inactive = 0
    for movement in movements:
        if movement.sold_at and not run.window.start <= movement.sold_at < run.window.end:
            continue
        if movement.key is None:
            unique.append(movement)
            continue
        previous = distinct.setdefault(movement.key, movement)
        if previous is movement:
            continue
        if typed_signature(asdict(previous)) == typed_signature(asdict(movement)):
            duplicates += 1
        else:
            conflicted.add(movement.key)
            for sku in {previous.external_id, movement.external_id}:
                issues[sku, "Linhas com o mesmo identificador de venda têm dados divergentes."] += 1
            for record in (previous, movement):
                provenance[record.external_id].append(movement_proof(record, "pendente"))
    unique.extend(movement for key, movement in distinct.items() if key not in conflicted)
    totals = defaultdict(Counter)
    line_counts = Counter()
    ignore_discounts = allow_unverified_units and run.store.provider == "cci"
    for movement in unique:
        if ignore_discounts and movement.external_id is None and movement.non_product_discount:
            run.non_product_discounts += 1
            continue
        if movement.inactive:
            inactive += 1
            provenance[movement.external_id].append(movement_proof(movement, "excluida"))
            continue
        external_id = movement.external_id
        if movement.issue or movement.key is None or external_id is None or movement.sold_at is None:
            reason = movement.issue or "Identificador do item ou produto não foi confirmado na venda."
            issues[external_id, reason] += 1
            provenance[external_id].append(movement_proof(movement, "pendente"))
            continue
        sold = quantity(movement.quantity)
        returned = 0 if movement.partial_return is None else quantity(movement.partial_return)
        unit = canonical_unit(movement.unit) or ("?" if allow_unverified_units else None)
        if not sold or returned is None or not 0 <= returned <= sold:
            issues[external_id, "Quantidade vendida ou devolvida inválida para uma PR em números inteiros."] += 1
            provenance[external_id].append(movement_proof(movement, "pendente"))
        elif sold == returned:
            inactive += 1
            provenance[external_id].append(movement_proof(movement, "excluida"))
        elif unit is None:
            issues[external_id, "Unidade da venda ausente ou não reconhecida."] += 1
            provenance[external_id].append(movement_proof(movement, "pendente"))
        else:
            totals[external_id][unit] += sold - returned
            line_counts[external_id] += 1
            provenance[external_id].append(movement_proof(movement, "incluida"))
    blocked = {sku for sku, _ in issues if sku is not None}
    run.unidentified_sale_occurrences = sum(count for (sku, _), count in issues.items() if sku is None)
    for (sku, reason), count in issues.items():
        run.pendency(sku, reason, [f"{run.store.provider.upper()} — {count} ocorrência(s) na leitura de {run.window.month}."],
                     provenance[sku] if sku is not None else provenance[sku][:5])
    return {sku: (units, line_counts[sku], provenance[sku]) for sku, units in totals.items()}, blocked, duplicates, inactive


def make_plan(run: MonthlyRun, sales: dict, blocked: set[str], products: dict[str, dict], now: datetime) -> list[tuple]:
    identities = {}
    occurrences = Counter()
    for external_id, product in products.items():
        try:
            sku = catalog_sku(product, run.store.provider)
        except ValueError as error:
            identities[external_id] = (None, None, str(error))
            continue
        unit = catalog_unit(product, run.store.provider)
        identities[external_id] = (sku, unit, None)
        if sku and unit:
            occurrences[sku, unit] += 1

    rows = []
    stale = 0
    for external_id, (units, receipt_count, provenance) in sorted(sales.items()):
        if external_id in blocked:
            continue
        if len(units) != 1:
            run.pendency(external_id, "O mesmo produto foi vendido em unidades diferentes no período.", [
                f"Vendas em {run.window.month} por unidade — {dict(units)}.",
            ], provenance)
            continue
        sold_unit, sold = next(iter(units.items()))
        run.net_sales += sold
        run.sold_skus += 1
        sale_proof = f"{run.store.provider.upper()} — {sold} {sold_unit} líquidos em {receipt_count} linha(s) de venda de {run.window.month}."
        product = products.get(external_id)
        if product is None:
            run.pendency(external_id, "Produto vendido ausente do catálogo sincronizado da loja.", [sale_proof], provenance)
            continue
        sku, unit, issue = identities[external_id]
        desc = source_text(product.get("description"), 1_000)
        stock = quantity(product.get("stock"))
        if not sku or not desc:
            issue = issue or "SKU comercial ou descrição ausente do catálogo sincronizado."
        elif not unit:
            issue = "Unidade explícita ausente do cadastro de estoque."
        elif unit != sold_unit:
            issue = f"Unidade de venda {sold_unit} diverge da unidade de estoque {unit}."
        elif occurrences[sku, unit] > 1:
            issue = "SKU e unidade correspondem a mais de um produto no catálogo da loja."
        elif stock is None or sold > MAX_QUANTITY:
            issue = "Saldo do estoque ou total vendido fora do formato inteiro aceito."
        try:
            reference = catalog_cost(product.get("cost_price"))
        except ValueError as error:
            issue = issue or str(error)
            reference = None
        synced = source_timestamp(product.get("synced_at"))
        stock_proof = f"Catálogo sincronizado {run.store.name} — produto {external_id}"
        stock_proof += f", leitura de {synced.astimezone(BAHIA).isoformat()}." if synced else ", data indisponível."
        if issue:
            run.pendency(sku or external_id, issue, [sale_proof, stock_proof], provenance)
            continue
        if synced is None or now - synced > STALE_AFTER:
            stale += 1
        need = max(sold - stock, 0)
        proofs = [sale_proof, stock_proof, f"Alvo {sold} menos saldo sincronizado {stock} gera compra de {need} {unit}."]
        proofs.extend(proof_sample(provenance))
        run.items.append({
            "sku": sku, "unidade": unit, "descricao": desc, "quantidade_liquida_vendida": sold,
            "estoque_atual": stock, "estoque_alvo": sold, "quantidade_a_comprar": need,
            "custo_referencia": reference, "evidencias": proofs, "proveniencia": provenance,
        })
        if need:
            rows.append((sku, unit, desc, stock, sold, reference, external_id, run.store.provider, run.window.month, sold,
                         synced.isoformat() if synced else ""))
    if stale:
        run.warnings.append(f"{stale} SKU(s) planejado(s) com data de estoque ausente ou anterior a 48 horas.")
    return rows


def run_monthly_agent(
    env_file: Path | None, store: ERPStore, window: MonthWindow, now: datetime, *, max_csv_bytes: int,
) -> MonthlyRun:
    run = MonthlyRun(store, window)
    period = f"{window.start.isoformat()} até {window.end.isoformat()} (fim exclusivo, America/Bahia)"
    run.event("objetivo", "concluido", f"Preparar a reposição de {store.name} pelas vendas realizadas no período {period}.")
    run.warnings.append("Alvo igual à quantidade líquida vendida no mês. Compra igual ao maior valor entre alvo menos saldo sincronizado e zero.")
    run.warnings.append(
        "O mês identifica as vendas de origem. As devoluções conhecidas na consulta ajustam essas vendas, "
        "inclusive quando ocorreram depois do mês."
    )
    if window.partial:
        run.warnings.append("Mês em andamento. O agente usa somente os movimentos até o corte indicado.")
    step = "loja"
    try:
        run.event(step, "iniciado", f"Conferindo o vínculo de {store.name} com {store.provider.upper()}.")
        with source_client(env_file) as source:
            store_id = resolve_store(source, store)
            if store_id is None:
                raise ERPUnavailable("A loja selecionada não tem um vínculo único no catálogo sincronizado.")
            run.event(step, "concluido", "Loja e provedor conferidos.")

            step = "vendas"
            run.event(step, "iniciado", f"Lendo vendas no {store.provider.upper()} para o período {period}.")
            if store.provider == "cci":
                movements = list(cci_sales(source, store_id, window))
                run.warnings.append(
                    "CCI usa o histórico sincronizado. A exclusão depende dos marcadores de devolução ou cancelamento recebidos."
                )
            else:
                token = tagplus_token(source, store_id, now)
                with tagplus_client() as tagplus:
                    movements = tagplus_sales(tagplus, token, window)
                run.warnings.append("A cobertura TagPlus corresponde às páginas apresentadas pela API de vendas no período consultado.")
            sales, blocked, duplicates, inactive = aggregate_sales(run, movements)
            run.event(step, "concluido", f"{len(sales)} produto(s) com venda apurada, {duplicates} repetição(ões) "
                      f"removida(s) e {inactive} linha(s) cancelada(s) ou devolvida(s) excluída(s).")

            step = "estoque"
            run.event(step, "iniciado", "Consultando saldos e unidades do catálogo sincronizado da loja.")
            products = current_catalog(source, store, store_id)
            run.event(step, "concluido", f"{len(products)} produto(s) localizado(s) no catálogo da loja.")

        step = "planejamento"
        run.event(step, "iniciado", "Aplicando a quantidade líquida vendida e o saldo sincronizado por SKU.")
        rows = make_plan(run, sales, blocked, products, now)
        if rows:
            stream = io.StringIO(newline="")
            writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")
            writer.writerow(MONTHLY_FIELDS)
            writer.writerows(rows)
            contents = stream.getvalue()
            if len(contents.encode("utf-8")) > max_csv_bytes:
                raise ERPUnavailable("O CSV excede o limite de 10 MB do planejamento.")
            validate_stock_csv(run.filename, contents, len(rows))
            run.csv_contents = contents
        run.event(step, "concluido", f"{len(rows)} linha(s) na PR e {len(run.pending)} pendência(s) para conferência.")
        run.event("conclusao", "concluido", "PR mensal preparada para conferência." if rows else
                  "Nenhuma linha de compra pôde ser preparada para o mês.")
    except ERPUnavailable as error:
        run.status = "falhou"
        run.items.clear()
        run.csv_contents = ""
        run.event(step, "falhou", str(error))
        run.event("conclusao", "falhou", "A requisição mensal não foi gerada.")
    return run
