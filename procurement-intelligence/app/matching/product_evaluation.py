"""Avaliação do sinal automático contra decisões humanas registradas."""
from collections import defaultdict
from collections.abc import Iterable

from app.matching.product_schemas import CategoryMetrics, Decision, MatchType, ProductMetrics


def ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def evaluate(rows: Iterable[tuple[Decision, MatchType | None, str]]) -> ProductMetrics:
    """Usa a previsão anterior ao feedback. Similar conta como não equivalente."""
    by_category: dict[str, list[bool]] = defaultdict(list)
    comparisons = automatic = tp = fp = tn = fn = 0
    for prediction, label, category in rows:
        comparisons += 1
        predicted_positive = prediction == Decision.AUTO_APPROVED
        automatic += predicted_positive
        if label is None:
            continue
        actual_positive = label in {MatchType.EXACT_MATCH, MatchType.EQUIVALENT}
        by_category[category].append(predicted_positive == actual_positive)
        tp += predicted_positive and actual_positive
        fp += predicted_positive and not actual_positive
        tn += not predicted_positive and not actual_positive
        fn += not predicted_positive and actual_positive
    return ProductMetrics(
        comparisons=comparisons, labeled_pairs=tp + fp + tn + fn,
        precision=ratio(tp, tp + fp), recall=ratio(tp, tp + fn), f1_score=ratio(2 * tp, 2 * tp + fp + fn),
        false_positive_rate=ratio(fp, fp + tn), automatic_match_coverage=ratio(automatic, comparisons),
        true_positives=tp, false_positives=fp, true_negatives=tn, false_negatives=fn,
        accuracy_by_category={category: CategoryMetrics(labeled_pairs=len(values), accuracy=sum(values) / len(values))
                              for category, values in sorted(by_category.items())},
    )
