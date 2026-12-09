"""Menempelkan panel legenda ke PNG hasil ekspor Gephi.

Gephi Preview tidak punya legenda bawaan, jadi legenda digambar di panel
putih di bagian bawah gambar. Warna diambil dari PNG hasil ekspor Gephi
(sampling piksel), sehingga harus disesuaikan bila warna di Gephi diubah.

Input : output/sna/gephi_komunitas.png, gephi_sentimen.png,
        komunitas.csv, centrality.csv, graph.gexf
Output: output/sna/gephi_komunitas_legenda.png, gephi_sentimen_legenda.png
"""
from pathlib import Path

import networkx as nx
import pandas as pd
from PIL import Image, ImageDraw, ImageFont

DIR = Path(__file__).resolve().parent / "output" / "sna"
FONT = "C:/Windows/Fonts/arial.ttf"
FONT_BOLD = "C:/Windows/Fonts/arialbd.ttf"
TEKS = (40, 40, 40)
TEKS_REDUP = (110, 110, 110)

# Warna hasil sampling dari PNG Gephi.
WARNA_KOMUNITAS = {
    0: "#73c000", 1: "#00c4ff", 2: "#7a3400", 3: "#ff8805", 4: "#ff5584",
    5: "#00bd94", 6: "#ff30e2", 7: "#9225ff", 8: "#ffe008", 9: "#bf0045",
}
WARNA_LAIN = "#c0c0c0"
WARNA_SENTIMEN = [
    ("Negatif", ["negatif"], "#cf0a00"),
    ("Positif", ["positif"], "#00b5f7"),
    ("Netral", ["netral"], "#ffdf35"),
    ("Seimbang / campuran", ["seimbang", "campuran"], "#8440ff"),
    ("Tidak teridentifikasi /\ntidak berlabel", ["tidak teridentifikasi", None], WARNA_LAIN),
]


def akun_giant_component():
    g = nx.read_gexf(DIR / "graph.gexf")
    giant = max(nx.weakly_connected_components(g), key=len)
    return {g.nodes[n].get("label", n) for n in giant} | set(giant)


def _font(path, ukuran):
    """Font Arial di Windows; fallback ke DejaVu bila dijalankan di Linux."""
    try:
        return ImageFont.truetype(path, ukuran)
    except OSError:
        nama = "DejaVuSans-Bold.ttf" if "bd" in path else "DejaVuSans.ttf"
        return ImageFont.truetype(nama, ukuran)


def tempel_legenda(nama_png, judul, baris, catatan, n_kolom):
    """Menempelkan panel legenda di BAWAH gambar Gephi.

    baris: list (warna_hex, teks_utama, teks_kecil). Isi legenda disusun
    dalam n_kolom kolom, diisi dari kiri ke kanan lalu ke baris berikutnya.
    """
    graf = Image.open(DIR / f"{nama_png}.png").convert("RGB")
    w, h = graf.size

    s = w / 4000  # skala relatif terhadap ekspor 4000 px
    f_judul = _font(FONT_BOLD, int(78 * s))
    f_utama = _font(FONT_BOLD, int(58 * s))
    f_kecil = _font(FONT, int(46 * s))
    r = int(30 * s)
    margin = int(160 * s)
    tinggi_judul = int(150 * s)
    tinggi_sel = int(190 * s)  # tinggi satu item legenda (2 baris teks)
    tinggi_catatan = int(130 * s)

    n_baris = -(-len(baris) // n_kolom)  # pembulatan ke atas
    tinggi_panel = (int(60 * s) + tinggi_judul + n_baris * tinggi_sel
                    + tinggi_catatan + int(60 * s))

    kanvas = Image.new("RGB", (w, h + tinggi_panel), "white")
    kanvas.paste(graf, (0, 0))
    d = ImageDraw.Draw(kanvas)

    # garis tipis pemisah antara gambar jaringan dan legenda
    d.line((margin, h, w - margin, h), fill=(215, 215, 215), width=max(2, int(4 * s)))

    y = h + int(60 * s)
    d.text((margin, y), judul, font=f_judul, fill=TEKS)
    y += tinggi_judul

    lebar_kolom = (w - 2 * margin) // n_kolom
    for i, (warna, utama, kecil) in enumerate(baris):
        kol, brs = i % n_kolom, i // n_kolom
        x = margin + kol * lebar_kolom
        yy = y + brs * tinggi_sel
        cy = yy + int(32 * s)
        d.ellipse((x, cy - r, x + 2 * r, cy + r), fill=warna)
        tx = x + 2 * r + int(30 * s)
        utama_1baris = utama.replace("\n", " ")
        d.text((tx, yy), utama_1baris, font=f_utama, fill=TEKS)
        if kecil:
            d.text((tx, yy + int(72 * s)), kecil, font=f_kecil, fill=TEKS_REDUP)

    y += n_baris * tinggi_sel + int(10 * s)
    d.text((margin, y), catatan.replace("\n", " "), font=f_kecil, fill=TEKS_REDUP)

    out = DIR / f"{nama_png}_legenda.png"
    kanvas.save(out, dpi=(300, 300))
    print("tersimpan:", out.name, kanvas.size)


def main():
    kom = pd.read_csv(DIR / "komunitas.csv").set_index("community")
    cen = pd.read_csv(DIR / "centrality.csv")
    giant = akun_giant_component()
    cen_g = cen[cen.username.isin(giant)]

    baris = []
    for k, warna in WARNA_KOMUNITAS.items():
        pusat = "@" + kom.loc[k, "akun_pagerank_tertinggi"].split(",")[0].strip()
        n = int((cen_g.community == k).sum())
        baris.append((warna, f"K{k}  {pusat}", f"{n} akun"))
    n_lain = int((~cen_g.community.isin(WARNA_KOMUNITAS)).sum())
    baris.append((WARNA_LAIN, "Komunitas kecil lainnya", f"{n_lain} akun"))
    tempel_legenda(
        "gephi_komunitas", "Komunitas (Louvain)", baris,
        f"Ukuran node = PageRank  ·  Komponen terbesar: {len(cen_g):,} akun".replace(",", "."),
        n_kolom=4,
    )

    baris = []
    total = len(cen_g)
    for teks, nilai, warna in WARNA_SENTIMEN:
        mask = cen_g.sentimen_dominan.isin([v for v in nilai if v])
        if None in nilai:
            mask |= cen_g.sentimen_dominan.isna()
        n = int(mask.sum())
        baris.append((warna, teks, f"{n} akun ({n / total:.1%})".replace(".", ",")))
    tempel_legenda(
        "gephi_sentimen", "Sentimen dominan akun", baris,
        "Ukuran node = PageRank  ·  Akun yang hanya disebut: sentimen dari tweet yang menyebutnya",
        n_kolom=3,
    )


if __name__ == "__main__":
    main()
