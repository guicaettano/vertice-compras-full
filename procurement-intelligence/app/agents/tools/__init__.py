"""Registro centralizado de ferramentas dos agentes."""
from .inventory import INVENTORY_TOOLS
from .purchasing import PURCHASING_TOOLS
from .sourcing import SOURCING_TOOLS

__all__ = ["INVENTORY_TOOLS", "PURCHASING_TOOLS", "SOURCING_TOOLS"]
