"""Pemeriksaan kualitas data; tidak membuang data, hanya melaporkan kondisinya.

Indikator anotasi: validitas JSON keluaran LLM dan konsistensi label aspek-sentimen.
"""
from .settings import ASPECTS, SENTIMENTS, UNIDENTIFIED


def _metric(name, total, valid, details=None):
    invalid = total - valid
    return {"check_name": name, "records_checked": total, "valid_count": valid,
            "invalid_count": invalid, "valid_percent": (100 * valid / total) if total else 100.0,
            "status": "pass" if invalid == 0 else "fail", "details": details or {}}


def annotation_quality(records):
    records = list(records)
    valid = sum(r[4] == "success" for r in records)
    pairs = [pair for _, _, pairs, _, status in records if status == "success" for pair in pairs]
    labels_valid = sum(a in ASPECTS and (s in SENTIMENTS or (a == UNIDENTIFIED and s is None)) for a, s in pairs)
    return [_metric("annotation_json_validity", len(records), valid),
            _metric("annotation_label_consistency", len(pairs), labels_valid)]


