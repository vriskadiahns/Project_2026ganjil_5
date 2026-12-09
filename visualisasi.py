"""
Grafik dan tabel Bab 4 dari label akhir 5 anotator dan hasil SNA.

Jalankan dari folder project SETELAH label_akhir.py dan sna.py --labels:
    python visualisasi.py

Hasil di output/visualisasi/:
    rm1_kappa_per_aspek.png              Kappa per aspek untuk tiga kelompok anotator
    rm2_aspek_sentimen_per_kebijakan.png batang bertumpuk aspek x sentimen per kebijakan (Bab 3.6)
    rm2_heatmap_nsr.png                  heatmap Net Sentiment Ratio kebijakan x aspek (Bab 3.6)
    rm2_tidak_teridentifikasi.png        proporsi tweet Tidak Teridentifikasi per kebijakan
    rm4_sentimen_per_komunitas.png       komposisi sentimen 10 komunitas terbesar (Bab 3.8)
    tabel_bab4.xlsx                      semua tabel, termasuk top-10 akun per ukuran centrality
                                         dengan kolom kategori_akun kosong untuk diisi manual
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.colors import LinearSegmentedColormap

ROOT = Path(__file__).resolve().parent
LABEL_DIR = ROOT / "output" / "label_akhir"
SNA_DIR = ROOT / "output" / "sna"
OUT = ROOT / "output" / "visualisasi"

EDWARD = ["Komunikasi", "Sumber Daya", "Disposisi", "Struktur Birokrasi"]
TT = "Tidak Teridentifikasi"
SENTIMEN = ["negatif", "netral", "positif"]
# Pasangan diverging: merah (kritik) - abu-abu netral - biru (dukungan)
WARNA_SENTIMEN = {"negatif": "#ec4647", "netral": "#8c8c8c", "positif": "#257de0"}
WARNA_KELOMPOK = ["#257de0", "#f47230", "#00b894"]  # slot kategorikal 1-3
TEKS, TEKS2, GRID = "#191919", "#666666", "#e6e6e6"

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "axes.edgecolor": "#bdbdbd",
    "axes.labelcolor": TEKS2, "xtick.color": TEKS2, "ytick.color": TEKS2,
    "axes.spines.top": False, "axes.spines.right": False, "axes.titlesize": 11,
    "axes.titleweight": "bold", "axes.titlecolor": TEKS, "savefig.dpi": 200,
})


def simpan(fig, nama):
    fig.savefig(OUT / nama, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"  {nama}")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
def muat_label_per_kebijakan():
    """Satu baris per (tweet, kebijakan, aspek, sentimen). Tweet multi-kebijakan dihitung di tiap kebijakan."""
    label = pd.read_csv(LABEL_DIR / "label_akhir_5anotator.csv", dtype={"tweet_id": str})
    tweets = pd.read_csv(SNA_DIR / "data_sna.csv", dtype={"tweet_id": str})[["tweet_id", "policy"]]
    tweets["policy"] = tweets["policy"].str.split(" | ", regex=False)
    tweets = tweets.explode("policy")
    return label.merge(tweets, on="tweet_id", how="inner"), tweets


def urutan_kebijakan(tweets):
    return tweets["policy"].value_counts().index.tolist()


# ---------------------------------------------------------------------------
# RM 1
# ---------------------------------------------------------------------------
def rm1(writer):
    kappa = pd.read_csv(LABEL_DIR / "kesepakatan.csv")
    tabel = kappa.pivot_table(index="aspek", columns=["tingkat", "kelompok"], values="kappa")
    tabel = tabel.reindex(EDWARD + [TT, "Semua aspek"])
    tabel.round(4).to_excel(writer, sheet_name="RM1_kappa")
    kappa.to_excel(writer, sheet_name="RM1_kappa_lengkap", index=False)
    pd.read_csv(LABEL_DIR / "ringkasan.csv").to_excel(writer, sheet_name="RM1_ringkasan_label", index=False)

    kelompok = ["Dua anotator manusia", "Tiga anotator LLM", "Gabungan lima anotator"]
    aspek = EDWARD + [TT, "Semua aspek"]
    fig, axes = plt.subplots(2, 1, figsize=(9, 7), sharex=True)
    for ax, tingkat, judul in zip(axes, ["aspek", "aspek_sentimen"], ["(a) Aspek", "(b) Aspek + Sentimen"]):
        x = np.arange(len(aspek))
        lebar = 0.26
        for i, (k, warna) in enumerate(zip(kelompok, WARNA_KELOMPOK)):
            nilai = [tabel.loc[a, (tingkat, k)] for a in aspek]
            bar = ax.bar(x + (i - 1) * lebar, nilai, lebar - 0.04, color=warna, label=k, zorder=3)
            ax.bar_label(bar, fmt="%.2f", fontsize=8, color=TEKS2, padding=2)
        ax.yaxis.grid(True, color=GRID, lw=0.8, zorder=0)
        ax.set_ylim(0, 1)
        ax.set_ylabel("Kappa")
        ax.set_title(judul, loc="left", fontsize=10.5)
    axes[1].set_xticks(x, [a.replace(" ", "\n") for a in aspek], fontsize=9)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.suptitle("Kesepakatan Antaranotator per Aspek", fontsize=13, fontweight="bold", color=TEKS)
    fig.legend(handles, labels, ncol=3, frameon=False, loc="upper center", bbox_to_anchor=(0.5, 0.955))
    fig.tight_layout(rect=(0, 0, 1, 0.935), h_pad=2)
    fig.subplots_adjust(top=0.85)
    simpan(fig, "rm1_kappa_per_aspek.png")


# ---------------------------------------------------------------------------
# RM 2
# ---------------------------------------------------------------------------
def rm2(writer, data, tweets):
    kebijakan = urutan_kebijakan(tweets)
    edward = data[data["aspect"].isin(EDWARD)]
    hitung = (edward.groupby(["policy", "aspect", "sentiment"]).size()
              .unstack("sentiment").reindex(columns=SENTIMEN).fillna(0).astype(int))
    hitung = hitung.reindex(pd.MultiIndex.from_product([kebijakan, EDWARD], names=["policy", "aspect"])).fillna(0).astype(int)
    hitung["total"] = hitung[SENTIMEN].sum(axis=1)
    hitung["NSR"] = np.where(hitung["total"] > 0, (hitung["positif"] - hitung["negatif"]) / hitung["total"].replace(0, np.nan), np.nan)
    hitung.round({"NSR": 3}).reset_index().to_excel(writer, sheet_name="RM2_aspek_sentimen_NSR", index=False)
    nsr = hitung["NSR"].unstack("aspect").reindex(index=kebijakan, columns=EDWARD)
    n = hitung["total"].unstack("aspect").reindex(index=kebijakan, columns=EDWARD)
    nsr.round(3).to_excel(writer, sheet_name="RM2_NSR_matriks")

    # Proporsi Tidak Teridentifikasi per kebijakan (dari tweet berlabel)
    per_tweet = data.groupby(["policy", "tweet_id"])["aspect"].agg(lambda v: set(v) == {TT})
    tt = per_tweet.groupby("policy").agg(tweet_berlabel="size", tidak_teridentifikasi="sum")
    tt["persen_tidak_teridentifikasi"] = (100 * tt["tidak_teridentifikasi"] / tt["tweet_berlabel"]).round(1)
    tt = tt.reindex(kebijakan)
    tt.to_excel(writer, sheet_name="RM2_tidak_teridentifikasi")

    # --- Batang bertumpuk: satu panel per kebijakan, skala sumbu masing-masing
    fig, axes = plt.subplots(5, 2, figsize=(9, 11))
    for ax, k in zip(axes.flat, kebijakan):
        bagian = hitung.loc[k]
        kiri = np.zeros(len(EDWARD))
        y = np.arange(len(EDWARD))
        for s in SENTIMEN:
            nilai = bagian[s].values
            ax.barh(y, nilai, left=kiri, color=WARNA_SENTIMEN[s], edgecolor="white", linewidth=1, height=0.68, label=s, zorder=3)
            kiri += nilai
        for yi, total in zip(y, kiri):
            ax.text(total, yi, f" {int(total)}", va="center", fontsize=8, color=TEKS2)
        ax.set_yticks(y, [a.replace(" B", "\nB") for a in EDWARD], fontsize=9)
        ax.invert_yaxis()
        ax.set_xlim(0, max(kiri.max() * 1.18, 1))
        ax.xaxis.grid(True, color=GRID, lw=0.8, zorder=0)
        ax.tick_params(axis="x", labelsize=8)
        n_tweet = tt.loc[k, "tweet_berlabel"] if k in tt.index and pd.notna(tt.loc[k, "tweet_berlabel"]) else 0
        ax.set_title(f"{k}  (n={n_tweet:.0f})", loc="left", fontsize=10.5)
    for ax in axes.flat[len(kebijakan):]:
        ax.axis("off")
    handles, labels = axes.flat[0].get_legend_handles_labels()
    fig.suptitle("Sentimen per Aspek pada Setiap Kebijakan", fontsize=13, fontweight="bold", color=TEKS)
    fig.legend(handles, [l.capitalize() for l in labels], ncol=3, frameon=False,
               loc="upper center", bbox_to_anchor=(0.5, 0.965))
    fig.tight_layout(rect=(0, 0, 1, 0.945), h_pad=1.6, w_pad=2)
    simpan(fig, "rm2_aspek_sentimen_per_kebijakan.png")

    # --- Heatmap NSR: diverging merah - abu-abu - biru, -1..1
    cmap = LinearSegmentedColormap.from_list("nsr", ["#c42f30", "#ec4647", "#efefef", "#257de0", "#1757ac"])
    cmap.set_bad("white")
    fig, ax = plt.subplots(figsize=(9, 6.2))
    im = ax.imshow(np.ma.masked_invalid(nsr.values.astype(float)), cmap=cmap, vmin=-1, vmax=1, aspect="auto")
    for i in range(nsr.shape[0]):
        for j in range(nsr.shape[1]):
            v, jumlah = nsr.iat[i, j], n.iat[i, j]
            if pd.isna(v):
                ax.text(j, i, "–", ha="center", va="center", color=TEKS2, fontsize=9)
                continue
            warna = "white" if abs(v) > 0.6 else TEKS
            ax.text(j, i - 0.13, f"{v:+.2f}", ha="center", va="center", color=warna, fontsize=10, fontweight="bold")
            ax.text(j, i + 0.22, f"n={int(jumlah)}", ha="center", va="center", color=warna, fontsize=7.5)
    ax.xaxis.tick_top()
    ax.set_xticks(range(len(EDWARD)), [a.replace(" ", "\n") for a in EDWARD])
    ax.set_yticks(range(len(kebijakan)), kebijakan)
    ax.tick_params(length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_xticks(np.arange(-0.5, len(EDWARD)), minor=True)
    ax.set_yticks(np.arange(-0.5, len(kebijakan)), minor=True)
    ax.grid(which="minor", color="white", lw=2)
    ax.tick_params(which="minor", length=0)
    bar = fig.colorbar(im, ax=ax, orientation="vertical", fraction=0.04, pad=0.03,
                       aspect=25, ticks=[-1, -0.5, 0, 0.5, 1])
    bar.outline.set_visible(False)
    bar.set_label("−1 = dikritik   ·   +1 = didukung", color=TEKS2, fontsize=9)
    ax.set_title("Net Sentiment Ratio (NSR)", loc="center", fontsize=13, pad=14)
    simpan(fig, "rm2_heatmap_nsr.png")

    # --- Proporsi Tidak Teridentifikasi
    fig, ax = plt.subplots(figsize=(9, 5.4))
    urut = tt.sort_values("persen_tidak_teridentifikasi")
    bar = ax.barh(urut.index, urut["persen_tidak_teridentifikasi"], color="#257de0", height=0.62, zorder=3)
    ax.bar_label(bar, labels=[f"{p:.1f}%  ({int(t)}/{int(b)})" for p, t, b in
                              zip(urut["persen_tidak_teridentifikasi"], urut["tidak_teridentifikasi"], urut["tweet_berlabel"])],
                 fontsize=8, color=TEKS2, padding=3)
    ax.set_xlim(0, 115)
    ax.xaxis.grid(True, color=GRID, lw=0.8, zorder=0)
    ax.set_xlabel("% tweet berlabel")
    ax.set_title("Tweet Tidak Teridentifikasi per Kebijakan", loc="center", fontsize=13, pad=12)
    simpan(fig, "rm2_tidak_teridentifikasi.png")


# ---------------------------------------------------------------------------
# RM 3
# ---------------------------------------------------------------------------
def rm3(writer):
    pd.read_csv(SNA_DIR / "statistik_graf.csv").to_excel(writer, sheet_name="RM3_statistik_graf", index=False)
    cent = pd.read_csv(SNA_DIR / "centrality.csv")
    kolom = ["username", "in_degree", "out_degree", "betweenness", "pagerank", "jumlah_tweet",
             "community", "kebijakan_dominan", "aspek_dominan", "sentimen_dominan", "sumber_sentimen"]
    for ukuran in ["in_degree", "out_degree", "betweenness", "pagerank"]:
        top = cent.nlargest(10, ukuran)[kolom].copy()
        top.insert(0, "peringkat", range(1, 11))
        top.insert(2, "kategori_akun", "")  # isi manual: media / pemerintah / tokoh / warga
        top.to_excel(writer, sheet_name=f"RM3_top10_{ukuran}", index=False)


# ---------------------------------------------------------------------------
# RM 4
# ---------------------------------------------------------------------------
def rm4(writer):
    kom = pd.read_csv(SNA_DIR / "komunitas.csv")
    kom.to_excel(writer, sheet_name="RM4_komunitas", index=False)

    cent = pd.read_csv(SNA_DIR / "centrality.csv")[["username", "community"]]
    tweets = pd.read_csv(SNA_DIR / "data_sna.csv", dtype={"tweet_id": str})
    tweets = tweets.merge(cent, left_on="author_username", right_on="username")
    tweets = tweets[tweets["community"].between(0, 9) & tweets["sentimen_tweet"].isin(SENTIMEN)]
    komposisi = tweets.groupby("community")["sentimen_tweet"].value_counts().unstack().reindex(columns=SENTIMEN).fillna(0)
    persen = komposisi.div(komposisi.sum(axis=1), axis=0) * 100

    fig, ax = plt.subplots(figsize=(9, 5.8))
    y = np.arange(len(persen))
    kiri = np.zeros(len(persen))
    for s in SENTIMEN:
        nilai = persen[s].values
        ax.barh(y, nilai, left=kiri, color=WARNA_SENTIMEN[s], edgecolor="white", linewidth=1.5, height=0.66, label=s, zorder=3)
        for yi, l, v in zip(y, kiri, nilai):
            if v >= 7:
                ax.text(l + v / 2, yi, f"{v:.0f}%", ha="center", va="center", fontsize=8,
                        color="white" if s != "netral" else TEKS)
        kiri += nilai
    utama = kom.set_index("community")["akun_pagerank_tertinggi"].str.split(", ").str[0]
    ax.set_yticks(y, [f"K{c}  @{utama.get(c, '')}  (n={int(komposisi.loc[c].sum())})" for c in persen.index], fontsize=9)
    ax.invert_yaxis()
    ax.set_xlim(0, 100)
    ax.set_xlabel("% tweet bersentimen")
    handles, labels = ax.get_legend_handles_labels()
    ax.legend(handles, [l.capitalize() for l in labels], ncol=3, frameon=False,
              loc="lower center", bbox_to_anchor=(0.5, 1.0))
    ax.set_title("Sentimen per Komunitas", loc="center", fontsize=13, pad=30)
    simpan(fig, "rm4_sentimen_per_komunitas.png")


def main():
    OUT.mkdir(exist_ok=True)
    data, tweets = muat_label_per_kebijakan()
    print(f"Membuat grafik di {OUT}")
    with pd.ExcelWriter(OUT / "tabel_bab4.xlsx") as writer:
        rm1(writer)
        rm2(writer, data, tweets)
        rm3(writer)
        rm4(writer)
    print("  tabel_bab4.xlsx")


if __name__ == "__main__":
    main()
