# Final Project Analisis Media Sosial — Kelompok 5

Analisis sentimen berbasis aspek terhadap opini publik di Platform X tentang 10 kebijakan pemerintah
(MBG, Karhutla, BPJS, Subsidi BBM, Polemik Desil, BSU, UMP/UMK, Kopdes Merah Putih, Efisiensi Anggaran,
PPN 12%), dilengkapi Social Network Analysis (SNA) jaringan reply/mention dan visualisasi Gephi.
Pelabelan dilakukan oleh 2 anotator manusia dan 3 anotator LLM.

## Struktur

```
├── final_pipeline/        scraping data X, lembar pelabelan manusia, anotasi tiga LLM
├── ekspor_label_llm.py    ekspor label tiga LLM dari PostgreSQL
├── label_akhir.py         label akhir 5 anotator (suara mayoritas) dan Kappa
├── sna.py                 jaringan reply/mention, centrality, komunitas, graph.gexf untuk Gephi
├── visualisasi.py         grafik dan tabel hasil
├── legenda_gephi.py       legenda untuk gambar ekspor Gephi
├── data/
│   ├── sebelum_anotasi/   data mentah hasil scraping
│   └── sesudah_anotasi/   label manusia, label LLM, dan data berlabel
└── output/                hasil perhitungan, SNA, dan grafik
```

## Alur

| Tahap | Perintah |
|---|---|
| 1. Scraping data X per hari | `python -m final_pipeline.cli collect-day --date YYYY-MM-DD` |
| 2. Lembar pelabelan untuk 2 anotator manusia | `python -m final_pipeline.cli export-day --annotator aqila --annotator berli` |
| 3. Anotasi tiga LLM dan Fleiss' Kappa | `python -m final_pipeline.cli annotate-day` |
| 4. Ekspor label LLM | `python ekspor_label_llm.py` |
| 5. Label akhir 5 anotator dan kesepakatan | `python label_akhir.py` |
| 6. SNA | `python sna.py --csv data/sebelum_anotasi/data_mentah.csv --labels output/label_akhir/label_akhir_5anotator.csv` |
| 7. Grafik, tabel, legenda Gephi | `python visualisasi.py` lalu `python legenda_gephi.py` |

Tahap 1–4 memerlukan PostgreSQL (`docker compose up -d`, lalu `python -m final_pipeline.cli init-db`)
dan berkas `.env` berisi API key (salin dari `.env.example`). Tahap 5–7 cukup memakai isi `data/` dan `output/`.

Anotator LLM: Gemini 3.5 Flash dan Gemma 4 31B (Gemini API), serta Qwen 3.8 27B (Groq API). Pedoman LLM ada di
`final_pipeline/annotation.py` (`GUIDELINE_BODY`).

Catatan: pada tahap 6, node dan edge jaringan selalu sama, tetapi jumlah komunitas Louvain dapat sedikit berbeda
bila urutan baris data masukan berbeda. Hasil di `output/sna/` dibuat dari data PostgreSQL.

## Data

| Berkas | Isi |
|---|---|
| `data/sebelum_anotasi/data_mentah.csv` | 5.547 unggahan X hasil scraping (teks, akun, waktu, metrik interaksi), tanpa label |
| `data/sesudah_anotasi/label_manusia_aqila.*`, `label_manusia_berli.*` | Lembar pelabelan dua anotator manusia yang sudah diisi |
| `data/sesudah_anotasi/label_llm_per_anotator.csv` | Label aspek-sentimen dari tiga LLM |
| `data/sesudah_anotasi/data_berlabel.csv` | Data mentah ditambah label akhir (aspek, sentimen) |
| `data/pedoman_anotasi_manusia.docx` | Pedoman pelabelan untuk anotator manusia |

## Hasil (`output/`)

| Folder | Isi |
|---|---|
| `label_akhir/` | Label akhir 5 anotator, Kappa (Cohen manusia, Fleiss LLM, Fleiss gabungan), ringkasan |
| `kesepakatan_llm/` | Fleiss' Kappa dan Cohen's Kappa berpasangan tiga LLM |
| `sna/` | Edge, centrality, komunitas, statistik graf, `graph.gexf`, proyek Gephi, gambar jaringan |
| `visualisasi/` | Grafik hasil, `tabel_bab4.xlsx`, diagram alur penelitian |

Data berisi teks unggahan dan username akun X; repositori ini bersifat private.
