"""Pembentukan label akhir.

Label akhir hanya berasal dari pasangan aspek-sentimen yang sama pada ketiga anotator.
Setiap pasangan yang disepakati menjadi satu baris; Tidak Teridentifikasi disimpan tanpa
sentimen. Unggahan tanpa pasangan yang disepakati tidak dipakai.
"""
import pandas as pd

from .annotation import pair_label
from .settings import ANNOTATORS, ASPECTS, UNIDENTIFIED

FINAL_COLUMNS = ["tweet_id", "aspect_final", "label_final", "label_gabungan_final", "jumlah_aspek_final"]


def agreed_pairs(annotations, tweet_id, names=ANNOTATORS):
    answers = [annotations[name].get(tweet_id) for name in names]
    if any(answer is None for answer in answers):
        return None
    return sorted(set.intersection(*(set(answer) for answer in answers)), key=lambda pair: ASPECTS.index(pair[0]))


def make_final_labels(tweets, annotations, names=ANNOTATORS):
    """tweets: DataFrame dengan tweet_id dan text; annotations: {anotator: {tweet_id: pairs}}."""
    info = tweets.assign(tweet_id=tweets["tweet_id"].astype(str)).drop_duplicates("tweet_id").set_index("tweet_id")
    rows, status = [], {}
    for tweet_id in info.index:
        agreed = agreed_pairs(annotations, tweet_id, names)
        if agreed is None:
            status[tweet_id] = "anotasi belum lengkap atau tidak valid"
            continue
        if not agreed:
            status[tweet_id] = "tidak dipakai (tidak ada pasangan yang sama)"
            continue
        status[tweet_id] = f"dipakai ({len(agreed)} baris)"
        for aspect, sentiment in agreed:
            rows.append({
                "tweet_id": tweet_id, **info.loc[tweet_id].to_dict(),
                "aspect_final": aspect,
                "label_final": None if aspect == UNIDENTIFIED else sentiment,
                "label_gabungan_final": pair_label(aspect, sentiment),
                "jumlah_aspek_final": len(agreed),
            })
    final = pd.DataFrame(rows)
    if final.empty:
        final = pd.DataFrame(columns=FINAL_COLUMNS + ["text"])
    return final, status


