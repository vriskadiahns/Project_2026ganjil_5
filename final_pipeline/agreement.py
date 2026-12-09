"""Kesepakatan antar-anotator.

Ukuran utama mengikuti jumlah anotator:
- tiga anotator (tiga LLM, atau tiga anotator manusia): Fleiss' Kappa;
- dua anotator manusia: Cohen's Kappa.

Karena satu unggahan dapat memiliki lebih dari satu aspek, unit penilaian adalah pasangan
(unggahan, aspek). Untuk setiap unit, setiap anotator memberi satu kategori:
- cakupan `aspect`: `dibahas` atau `tidak dibahas`;
- cakupan `aspect_sentiment`: `positif`, `negatif`, `netral`, atau `tidak dibahas`
  (Tidak Teridentifikasi: `dibahas` atau `tidak dibahas`, karena tidak memiliki sentimen).
Perhitungan memakai unggahan yang memiliki hasil anotasi valid dari seluruh anotator.

Sebagai pelengkap juga dihitung metrik berpasangan: Cohen's Kappa (binary relevance),
rata-rata Jaccard Similarity, dan Percent Agreement.
"""
from collections import Counter
from itertools import combinations

from sklearn.metrics import cohen_kappa_score

from .annotation import pair_label
from .settings import ANNOTATORS, ASPECTS, EDWARD_ASPECTS, SENTIMENTS, UNIDENTIFIED

ASPECT_UNIVERSE = tuple(ASPECTS)
PAIR_UNIVERSE = tuple(f"{a}-{s}" for a in EDWARD_ASPECTS for s in SENTIMENTS) + (UNIDENTIFIED,)


def _binary_kappa(left_sets, right_sets, universe):
    left, right = [], []
    for l_set, r_set in zip(left_sets, right_sets):
        for label in universe:
            left.append(label in l_set)
            right.append(label in r_set)
    if len(set(left + right)) < 2:
        return None
    return float(cohen_kappa_score(left, right))


def _views(pairs):
    return {a for a, _ in pairs}, {pair_label(a, s) for a, s in pairs}


def common_valid_ids(annotations, names=ANNOTATORS):
    return sorted(set.intersection(*(set(annotations.get(name, {})) for name in names)))


def pairwise_agreement(annotations, names=ANNOTATORS):
    """annotations: {anotator: {tweet_id: [(aspect, sentiment), ...]}} -> daftar metrik."""
    tweet_ids = common_valid_ids(annotations, names)
    metrics = []
    for first, second in combinations(names, 2):
        pair = f"{first}-{second}"
        views = {name: [_views(annotations[name][t]) for t in tweet_ids] for name in (first, second)}
        for index, scope, universe in ((0, "aspect", ASPECT_UNIVERSE), (1, "aspect_sentiment", PAIR_UNIVERSE)):
            left = [v[index] for v in views[first]]
            right = [v[index] for v in views[second]]
            jaccard = [len(a & b) / len(a | b) for a, b in zip(left, right) if a | b]
            exact = [a == b for a, b in zip(left, right)]
            for name, value in (
                ("cohen_kappa", _binary_kappa(left, right, universe)),
                ("jaccard_mean", sum(jaccard) / len(jaccard) if jaccard else None),
                ("percent_agreement", 100 * sum(exact) / len(exact) if exact else None),
            ):
                metrics.append({"annotator_pair": pair, "scope": scope, "metric_name": name, "value": value, "n_tweets": len(tweet_ids)})
    return metrics


NOT_DISCUSSED = "tidak dibahas"
DISCUSSED = "dibahas"


def unit_ratings(annotations, names, scope, tweet_ids=None, aspects=ASPECTS):
    """[(tweet_id, aspek, [kategori anotator 1, 2, ...])] untuk setiap unit (unggahan, aspek)."""
    tweet_ids = common_valid_ids(annotations, names) if tweet_ids is None else tweet_ids
    units = []
    for tweet_id in tweet_ids:
        given = [dict(annotations[name][tweet_id]) for name in names]
        for aspect in aspects:
            ratings = []
            for answer in given:
                if aspect not in answer:
                    ratings.append(NOT_DISCUSSED)
                elif scope == "aspect" or aspect not in EDWARD_ASPECTS or not answer[aspect]:
                    ratings.append(DISCUSSED)
                else:
                    ratings.append(answer[aspect])
            units.append((tweet_id, aspect, ratings))
    return units


def fleiss_kappa(rating_lists):
    """Fleiss' Kappa; setiap elemen berisi kategori dari seluruh anotator untuk satu unit."""
    rating_lists = [r for r in rating_lists if r]
    if not rating_lists:
        return None
    n = len(rating_lists[0])
    if n < 2 or any(len(r) != n for r in rating_lists):
        raise ValueError("Fleiss' Kappa membutuhkan jumlah anotator yang sama (minimal dua) pada setiap unit.")
    categories = sorted({c for r in rating_lists for c in r})
    counts = [Counter(r) for r in rating_lists]
    units = len(rating_lists)
    p_i = [(sum(v * v for v in c.values()) - n) / (n * (n - 1)) for c in counts]
    p_bar = sum(p_i) / units
    p_j = [sum(c[k] for c in counts) / (units * n) for k in categories]
    p_e = sum(p * p for p in p_j)
    if abs(1 - p_e) < 1e-12:
        return None
    return (p_bar - p_e) / (1 - p_e)


def _cohen(rating_lists):
    left, right = [r[0] for r in rating_lists], [r[1] for r in rating_lists]
    if len(set(left + right)) < 2:
        return None
    return float(cohen_kappa_score(left, right))


def overall_agreement(annotations, names, label=None, aspects=ASPECTS):
    """Fleiss' Kappa untuk tiga anotator atau lebih, Cohen's Kappa untuk dua anotator.

    Mengembalikan metrik keseluruhan dan per aspek untuk kedua cakupan.
    """
    names = tuple(names)
    if len(names) < 2:
        raise ValueError("Minimal dua anotator.")
    metric = "fleiss_kappa" if len(names) >= 3 else "cohen_kappa"
    compute = fleiss_kappa if len(names) >= 3 else _cohen
    group = label or "-".join(names)
    tweet_ids = common_valid_ids(annotations, names)
    metrics = []
    for scope in ("aspect", "aspect_sentiment"):
        units = unit_ratings(annotations, names, scope, tweet_ids, aspects)
        ratings = [r for _, _, r in units]
        metrics.append({"annotator_pair": group, "scope": scope, "metric_name": metric, "aspect": "semua",
                        "value": compute(ratings), "n_tweets": len(tweet_ids), "n_units": len(units)})
        full = sum(len(set(r)) == 1 for r in ratings)
        metrics.append({"annotator_pair": group, "scope": scope, "metric_name": "percent_agreement", "aspect": "semua",
                        "value": 100 * full / len(ratings) if ratings else None, "n_tweets": len(tweet_ids), "n_units": len(units)})
        for aspect in aspects:
            subset = [r for _, a, r in units if a == aspect]
            metrics.append({"annotator_pair": group, "scope": scope, "metric_name": metric, "aspect": aspect,
                            "value": compute(subset), "n_tweets": len(tweet_ids), "n_units": len(subset)})
    return metrics






def overall_fleiss(metrics, scope="aspect_sentiment"):
    """Fleiss' Kappa gabungan tiga LLM (keseluruhan) untuk dilaporkan."""
    return next((m["value"] for m in metrics if m["metric_name"] == "fleiss_kappa" and m["scope"] == scope
                 and m.get("aspect") == "semua"), None)




def interpret_kappa(value):
    """Kategori Landis dan Koch (1977); berlaku untuk Cohen's dan Fleiss' Kappa."""
    if value is None:
        return "tidak terdefinisi"
    for limit, label in ((0, "buruk"), (0.20, "sangat rendah"), (0.40, "cukup"), (0.60, "sedang"), (0.80, "substansial")):
        if value <= limit:
            return label
    return "hampir sempurna"


# Kompatibilitas dengan nama lama.
