"""Similaridades lexicais em escala 0–100."""
from collections.abc import Callable

from rapidfuzz import fuzz


def scores(a: str, b: str) -> dict[str, float]:
    """Calcula os cinco escores utilizados no treinamento."""
    scorers: dict[str, Callable[[str, str], float]] = {
        "wratio": fuzz.WRatio, "token_sort_ratio": fuzz.token_sort_ratio,
        "token_set_ratio": fuzz.token_set_ratio, "partial_ratio": fuzz.partial_ratio,
        "ratio": fuzz.ratio,
    }
    return {f"score_{name}": scorer(a, b) for name, scorer in scorers.items()}

