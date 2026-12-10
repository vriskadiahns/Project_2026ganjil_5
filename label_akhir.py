"""
Label akhir dari lima anotator (2 manusia + 3 LLM) dengan suara mayoritas, sesuai Bab 2.4.4,
sekaligus menghitung kesepakatan antaranotator (RM 1).

Aturan suara mayoritas per pasangan tweet-aspek:
  - aspek masuk label akhir bila dipilih >= 3 dari 5 anotator;
  - sentimennya = sentimen terbanyak di antara anotator yang memilih aspek itu;
  - bila sentimen seri, aspek itu dibuang;
  - Tidak Teridentifikasi juga butuh >= 3 suara; bila ada aspek Edward III yang lolos pada
    tweet yang sama, Tidak Teridentifikasi dibuang (definisinya: tidak membahas keempat aspek);
  - tweet tanpa aspek yang lolos tidak diberi label dan jumlahnya dilaporkan.

Kesepakatan dihitung pada unit pasangan tweet-aspek (5.547 x 5 unit), dua tingkat:
  - aspek          : pilihan = dipilih / tidak dipilih
  - aspek_sentimen : pilihan = tidak / positif / negatif / netral (Tidak Teridentifikasi: tidak / ya)

Jalankan dari folder project:
    python label_akhir.py           # label akhir + kesepakatan, hasil disimpan ke output/label_akhir/
    python label_akhir.py --kappa   # hanya menghitung Cohen's dan Fleiss' Kappa, hasil di terminal

Hasil di output/label_akhir/:
    label_akhir_5anotator.csv   tweet_id, aspect, sentiment, suara_aspek, suara_sentimen  (input sna.py --labels)
    status_per_tweet.csv        status tiap tweet (berlabel / tidak) dan alasannya
    kesepakatan.csv             Cohen's Kappa manusia, Fleiss' Kappa 3 LLM, Fleiss' Kappa 5 anotator
    ringkasan.csv               jumlah tweet berlabel, aspek dibuang karena seri, dst.
"""

import argparse
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "label_akhir"
HUMAN = {"aqila": ROOT / "data" / "sesudah_anotasi" / "label_manusia_aqila.csv",
         "berli": ROOT / "data" / "sesudah_anotasi" / "label_manusia_berli.csv"}
LLM_FILE = ROOT / "data" / "sesudah_anotasi" / "label_llm_per_anotator.csv"
LLM = ["gemini-3.5-flash", "gemma-4-31b-it", "qwen3.8-27b"]
EDWARD = ["Komunikasi", "Sumber Daya", "Disposisi", "Struktur Birokrasi"]
TT = "Tidak Teridentifikasi"
ASPECTS = EDWARD + [TT]
MIN_VOTES = 3


def load_human(name, path):
    """Format lebar Excel (satu kolom per aspek) -> format panjang."""
    wide = pd.read_csv(path, dtype=str)
    rows = []
    for aspect in ASPECTS:
        values = wide[aspect].str.strip().str.lower()
        for tweet_id, value in zip(wide["tweet_id"], values):
            if pd.isna(value) or value == "":
                continue
            rows.append({"tweet_id": tweet_id, "annotator": name, "aspect": aspect,
                         "sentiment": None if aspect == TT else value})
    return pd.DataFrame(rows), set(wide["tweet_id"])


def load_all():
    frames, ids = [], None
    for name, path in HUMAN.items():
        frame, frame_ids = load_human(name, path)
        frames.append(frame)
        ids = frame_ids if ids is None else ids & frame_ids
    llm = pd.read_csv(LLM_FILE, dtype=str)[["tweet_id", "annotator", "aspect", "sentiment"]]
    frames.append(llm)
    ids &= set(llm["tweet_id"])
    data = pd.concat(frames, ignore_index=True)
    data["sentiment"] = data["sentiment"].str.strip().str.lower()
    data.loc[data["aspect"] == TT, "sentiment"] = None
    return data[data["tweet_id"].isin(ids)], sorted(ids)


def rating_table(data, annotators, ids, level):
    """Satu baris per (tweet, aspek), satu kolom per anotator, isi = pilihan kategori."""
    full = pd.MultiIndex.from_product([ids, ASPECTS], names=["tweet_id", "aspect"])
    table = pd.DataFrame(index=full)
    for name in annotators:
        part = data[data["annotator"] == name].set_index(["tweet_id", "aspect"])
        if level == "aspek":
            choice = pd.Series("dipilih", index=part.index)
        else:
            choice = part["sentiment"].fillna("ya")
        table[name] = choice.reindex(full).fillna("tidak")
    return table


def fleiss(table):
    # counts[i, j] = jumlah anotator yang memilih kategori j pada unit i
    categories = sorted(pd.unique(table.to_numpy().ravel()))
    counts = np.column_stack([(table == c).sum(axis=1).to_numpy() for c in categories])
    n = counts.sum(axis=1)[0]
    p_i = ((counts * (counts - 1)).sum(axis=1)) / (n * (n - 1))
    p_j = counts.sum(axis=0) / counts.sum()
    p_bar, p_e = p_i.mean(), (p_j ** 2).sum()
    return (p_bar - p_e) / (1 - p_e)


def cohen(table):
    a, b = table.iloc[:, 0], table.iloc[:, 1]
    p_o = (a == b).mean()
    cats = set(a) | set(b)
    p_e = sum((a == c).mean() * (b == c).mean() for c in cats)
    return (p_o - p_e) / (1 - p_e)


def interpret(k):
    k = round(k, 2)  # Tabel 2.1 memakai dua desimal
    for limit, label in [(0, "buruk (poor)"), (0.20, "sangat rendah (slight)"), (0.40, "cukup (fair)"),
                         (0.60, "sedang (moderate)"), (0.80, "substansial (substantial)")]:
        if k <= limit if limit else k < 0:
            return label
    return "hampir sempurna (almost perfect)"


def agreement(data, ids):
    groups = [("Dua anotator manusia", ["aqila", "berli"], "Cohen's Kappa"),
              ("Tiga anotator LLM", LLM, "Fleiss' Kappa"),
              ("Gabungan lima anotator", ["aqila", "berli"] + LLM, "Fleiss' Kappa")]
    rows = []
    for level in ["aspek", "aspek_sentimen"]:
        tables = {g: rating_table(data, names, ids, level) for g, names, _ in groups}
        for group, names, measure in groups:
            func = cohen if measure.startswith("Cohen") else fleiss
            table = tables[group]
            for scope in ["Semua aspek"] + ASPECTS:
                sub = table if scope == "Semua aspek" else table.xs(scope, level="aspect", drop_level=False)
                k = func(sub)
                rows.append({"kelompok": group, "ukuran": measure, "tingkat": level, "aspek": scope,
                             "kappa": round(k, 4), "interpretasi": interpret(k), "n_unit": len(sub)})
    return pd.DataFrame(rows)


def majority(data, ids):
    labels, status, tie_count = [], [], 0
    grouped = {k: v for k, v in data.groupby("tweet_id")}
    for tweet_id in ids:
        votes = grouped.get(tweet_id, pd.DataFrame(columns=data.columns))
        passed, reasons = [], []
        for aspect in EDWARD:
            chosen = votes[votes["aspect"] == aspect]
            if chosen["annotator"].nunique() < MIN_VOTES:
                continue
            ranking = Counter(chosen["sentiment"].dropna()).most_common()
            if len(ranking) > 1 and ranking[0][1] == ranking[1][1]:
                tie_count += 1
                reasons.append(f"{aspect}: sentimen seri {dict(ranking)}")
                continue
            passed.append({"tweet_id": tweet_id, "aspect": aspect, "sentiment": ranking[0][0],
                           "suara_aspek": chosen["annotator"].nunique(), "suara_sentimen": ranking[0][1]})
        tt_votes = votes.loc[votes["aspect"] == TT, "annotator"].nunique()
        if not passed and tt_votes >= MIN_VOTES:
            passed.append({"tweet_id": tweet_id, "aspect": TT, "sentiment": None,
                           "suara_aspek": tt_votes, "suara_sentimen": None})
        labels.extend(passed)
        status.append({"tweet_id": tweet_id, "berlabel": bool(passed), "jumlah_aspek": len(passed),
                       "aspek": " | ".join(p["aspect"] for p in passed),
                       "catatan": "; ".join(reasons) if reasons else ("" if passed else "tidak ada aspek dengan >= 3 suara")})
    return pd.DataFrame(labels), pd.DataFrame(status), tie_count


def tampilkan_kappa(kappa):
    """Cetak Kappa per kelompok anotator: baris = aspek, kolom = tingkat."""
    for (group, measure), part in kappa.groupby(["kelompok", "ukuran"], sort=False):
        print(f"\n=== {group} ({measure}) ===")
        table = part.pivot(index="aspek", columns="tingkat", values="kappa").reindex(["Semua aspek"] + ASPECTS)
        overall = part[part["aspek"] == "Semua aspek"].set_index("tingkat")["interpretasi"]
        table = table[["aspek", "aspek_sentimen"]].rename_axis(index=None, columns=None)
        print(table.to_string(float_format=lambda v: f"{v:.4f}"))
        print("Interpretasi (semua aspek): " + "; ".join(f"{k} = {v}" for k, v in overall.items()))


def main():
    parser = argparse.ArgumentParser(description="Label akhir lima anotator dan kesepakatan antaranotator.")
    parser.add_argument("--kappa", action="store_true", help="hanya hitung Cohen's dan Fleiss' Kappa, tanpa menyimpan berkas")
    args = parser.parse_args()

    data, ids = load_all()
    print(f"Tweet yang dilabeli kelima anotator: {len(ids):,}")
    print(f"Unit penilaian: {len(ids):,} tweet x {len(ASPECTS)} aspek = {len(ids) * len(ASPECTS):,}")
    if args.kappa:
        print("\nMenghitung kesepakatan ...")
        tampilkan_kappa(agreement(data, ids))
        return

    OUT.mkdir(parents=True, exist_ok=True)

    labels, status, ties = majority(data, ids)
    labels.to_csv(OUT / "label_akhir_5anotator.csv", index=False, encoding="utf-8-sig")
    status.to_csv(OUT / "status_per_tweet.csv", index=False, encoding="utf-8-sig")

    summary = {
        "tweet_total": len(ids),
        "tweet_berlabel": int(status["berlabel"].sum()),
        "tweet_tidak_berlabel": int((~status["berlabel"]).sum()),
        "tweet_berlabel_aspek_edward": int(labels.loc[labels["aspect"] != TT, "tweet_id"].nunique()),
        "tweet_tidak_teridentifikasi": int((labels["aspect"] == TT).sum()),
        "pasangan_aspek_dibuang_karena_sentimen_seri": ties,
    }
    for aspect in EDWARD:
        part = labels[labels["aspect"] == aspect]["sentiment"].value_counts()
        for s in ["positif", "negatif", "netral"]:
            summary[f"{aspect} - {s}"] = int(part.get(s, 0))
    pd.Series(summary, name="nilai").rename_axis("ringkasan").to_csv(OUT / "ringkasan.csv", encoding="utf-8-sig")
    print("\n=== Ringkasan label akhir ===")
    for k, v in summary.items():
        print(f"{k:45}: {v:,}")

    print("\nMenghitung kesepakatan ...")
    kappa = agreement(data, ids)
    kappa.to_csv(OUT / "kesepakatan.csv", index=False, encoding="utf-8-sig")
    print(kappa[kappa["aspek"] == "Semua aspek"].to_string(index=False))
    print(f"\nHasil disimpan di {OUT}")


if __name__ == "__main__":
    main()
