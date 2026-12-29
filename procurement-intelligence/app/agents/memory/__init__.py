"""Memória compartilhada, persistente e isolada por loja entre os agentes."""
from .product_links import find_product_links, record_product_link, revoke_product_link
from .purchase_history import list_purchase_memory, record_purchase_memory
from .repository import is_valid_memory
from .supplier_memory import get_supplier_memory, list_supplier_memories, upsert_supplier_memory

__all__ = [
    "find_product_links",
    "get_supplier_memory",
    "is_valid_memory",
    "list_purchase_memory",
    "list_supplier_memories",
    "record_product_link",
    "record_purchase_memory",
    "revoke_product_link",
    "upsert_supplier_memory",
]
