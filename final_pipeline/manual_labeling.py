"""Pengambilan data per hari dan lembar pelabelan untuk anotator manusia.

1. collect-day: data satu hari kalender WIB diambil dari API X dan disimpan ke PostgreSQL.
2. export-day: data diekspor ke lembar Excel untuk setiap anotator manusia, tanpa memanggil API.
3. check-manual-labels: lembar yang sudah diisi diperiksa kelengkapan dan validitasnya.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from .collection import ingest_policy, store_ingestion
from .policies import POLICY_KEYWORDS
from .settings import EDWARD_ASPECTS, SENTIMENTS, UNIDENTIFIED, settings
from .storage import query

# WIB tidak memakai daylight saving, jadi offset tetap cukup (tanpa paket tzdata di Windows).
WIB = timezone(timedelta(hours=7), "WIB")

# Sama dengan dokumen "Pedoman Anotasi ABSA Kebijakan Pemerintah pada Platform X" (versi ringkas)
# dan dengan aturan pada instruksi LLM (annotation.GUIDELINE).
FILL_ROWS = [
    ("no, tweet_id, kebijakan, keyword, waktu, teks", "Jangan diubah."),
    ("Komunikasi, Sumber Daya, Disposisi, Struktur Birokrasi", "Pilih positif, negatif, atau netral (dropdown) pada aspek yang dibahas. Aspek yang tidak dibahas dikosongkan."),
    (UNIDENTIFIED, "Isi 'ya' bila unggahan tidak membahas keempat aspek. Keempat kolom aspek dikosongkan."),
    ("catatan", "Boleh diisi kalau ragu. Label tetap wajib diisi."),
]
EXAMPLE_ROWS = [
    ("Info pencairan BSU jelas banget, lengkap sama cara ceknya", "positif", "", "", "", ""),
    ("Pertalite kosong lagi di tiga SPBU", "", "negatif", "", "", ""),
    ("Datanya kacau, yang mampu dapat bansos, petugasnya juga main pungli", "", "", "negatif", "negatif", ""),
    ("Semoga program ini lancar dan amanah", "", "", "", "", "ya"),
]
GUIDE_ROWS = [
    ("Komunikasi", "\"Informasinya bagaimana?\" Cara pemerintah memberi tahu masyarakat: pengumuman, sosialisasi, penjelasan atau klaim pejabat, informasi jelas/membingungkan/bertentangan. Bukan: pejabat dituduh bohong (Disposisi) atau aturannya rumit (Struktur Birokrasi)."),
    ("Sumber Daya", "\"Apa dan berapa banyak yang diberikan?\" Uang, barang, atau fasilitas, jumlah maupun mutunya: anggaran, besar bantuan/subsidi/UMP, stok BBM, alat dan petugas, rasa dan gizi MBG. Bukan: siapa yang dapat atau kapan cair (Struktur Birokrasi)."),
    ("Disposisi", "\"Bagaimana sikap dan kelakuan pelaksananya?\" Jujur, peduli, serius atau tidak: korupsi, pungli, bantuan dipotong, lalai, lamban, pencitraan, kampanye, juga pujian untuk petugas. Bukan: salah karena sistem/data tanpa kesengajaan (Struktur Birokrasi)."),
    ("Struktur Birokrasi", "\"Aturan dan prosesnya bagaimana?\" Sistem dan prosedur: data penerima (DTSEN, desil), salah sasaran karena data, syarat dan alur daftar, telat cair, verifikasi, koordinasi antarinstansi, izin. Bukan: jumlah atau mutu bantuan (Sumber Daya)."),
    (UNIDENTIFIED, "\"Tidak membahas empat hal di atas.\" Doa/harapan umum, tolak/dukung tanpa alasan, ajakan ideologis, candaan, balasan layanan pelanggan akun resmi, topik di luar kebijakan."),
    ("positif", "Memuji, mendukung, berterima kasih, puas (dinilai terhadap aspeknya, bukan tokohnya)."),
    ("negatif", "Mengkritik, mengeluh, khawatir, menuntut perbaikan, menyindir; sarkasme dan pertanyaan retoris termasuk negatif."),
    ("netral", "Berita, data, pengumuman, atau pertanyaan biasa tanpa sikap."),
    ("Kalau ragu", "Pilih aspek yang paling menjadi pokok bahasan; aspek lain hanya bila dinilai jelas dalam kalimat tersendiri."),
    ("Kalau ragu", "Bantuan kurang/jelek = Sumber Daya; telat cair atau salah sasaran karena data = Struktur Birokrasi."),
    ("Kalau ragu", "Pernyataan pejabat membingungkan = Komunikasi; pejabat dituduh bohong, curang, pencitraan = Disposisi."),
    ("Kalau ragu", "Tidak tahu cara daftar karena tak ada sosialisasi = Komunikasi; syarat daftar rumit = Struktur Birokrasi."),
    ("Kalau ragu", "Sentimen campur dalam satu aspek = pilih yang paling kuat; seimbang = netral."),
    ("Aturan kerja", "Nilai dari teks saja (jangan buka tautan/gambar/profil). Kerjakan sendiri tanpa diskusi atau ChatGPT/LLM. Jangan hapus, tambah, atau urutkan ulang baris."),
]


def day_range(date_text=None):
    """Rentang [00:00, 24:00) WIB; default kemarin (hari terakhir yang sudah lengkap)."""
    day = datetime.strptime(date_text, "%Y-%m-%d").date() if date_text else (datetime.now(WIB) - timedelta(days=1)).date()
    start = datetime(day.year, day.month, day.day, tzinfo=WIB)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def collect_day(start_at, end_at, policies, api_key, run_id=None, refetch=False, *, blipbird_key=None):
    """Ingestion dan penyimpanan satu hari; rentang yang sudah tersimpan tidak diambil ulang.
    Setelah disimpan, duplikat teks ditandai."""
    from .storage import mark_duplicates
    usage, partial, stored = {}, [], 0
    for policy in policies:
        batch = ingest_policy(policy, POLICY_KEYWORDS[policy], start_at, end_at, api_key, run_id=run_id, refetch=refetch,
                              blipbird_key=blipbird_key)
        stored += store_ingestion(batch, run_id)
        partial.extend(batch.partial_details)
        for name, value in batch.usage.items():
            usage[name] = usage.get(name, 0) + value
    return {"stored": stored, "usage": usage, "partial": partial, "duplikat": mark_duplicates()}


def fetch_day_tweets(start_at=None, end_at=None, policies=None):
    """Satu baris per unggahan (bukan duplikat); kebijakan digabung bila lebih dari satu.

    Tanpa start_at/end_at berarti seluruh data hasil pengumpulan.
    """
    rows = query(
        """SELECT t.tweet_id, string_agg(p.policy, ' | ' ORDER BY p.policy) AS policy, t.keyword, t.created_at,
                  t.author_username, t.text
           FROM tweets t JOIN policy_tweets p USING(tweet_id)
           WHERE t.source='pipeline' AND NOT t.is_duplicate
             AND (%s::timestamptz IS NULL OR t.created_at >= %s) AND (%s::timestamptz IS NULL OR t.created_at < %s)
             AND (%s::text[] IS NULL OR t.tweet_id IN (SELECT tweet_id FROM policy_tweets WHERE policy = ANY(%s::text[])))
           GROUP BY t.tweet_id, t.keyword, t.created_at, t.author_username, t.text
           ORDER BY min(p.policy), t.created_at, t.tweet_id""",
        (start_at, start_at, end_at, end_at, policies, policies),
    )
    frame = pd.DataFrame(rows, columns=["tweet_id", "policy", "keyword", "created_at", "author_username", "text"])
    if not frame.empty:
        frame["created_at"] = pd.to_datetime(frame["created_at"], utc=True).dt.tz_convert(WIB).dt.strftime("%Y-%m-%d %H:%M")
    return frame


def export_sheet(frame, path):
    """Lembar Excel: satu baris per unggahan, kolom aspek berisi pilihan sentimen."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta_columns = ["no", "tweet_id", "kebijakan", "keyword", "waktu (WIB)", "teks"]
    label_columns = list(EDWARD_ASPECTS) + [UNIDENTIFIED, "catatan"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "pelabelan"
    sheet.append(meta_columns + label_columns)
    for number, row in enumerate(frame.itertuples(index=False), start=1):
        sheet.append([number, str(row.tweet_id), row.policy, row.keyword, row.created_at, row.text] + [""] * len(label_columns))

    header_fill = PatternFill("solid", fgColor="DDE7F0")
    for cell in sheet[1]:
        cell.font, cell.fill = Font(bold=True), header_fill
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    widths = {"A": 6, "B": 22, "C": 18, "D": 18, "E": 17, "F": 70}
    for letter, width in widths.items():
        sheet.column_dimensions[letter].width = width
    last = max(sheet.max_row, 2)
    for row in sheet.iter_rows(min_row=2, max_row=last, min_col=6, max_col=6):
        row[0].alignment = Alignment(wrap_text=True, vertical="top")
    first_label = len(meta_columns) + 1
    sentiment = DataValidation(type="list", formula1='"' + ",".join(SENTIMENTS) + '"', allow_blank=True,
                               error="Isi positif, negatif, atau netral (atau kosongkan).", showErrorMessage=True,
                               promptTitle="Aspek dibahas?", prompt="Ya: pilih positif/negatif/netral. Tidak: kosongkan.",
                               showInputMessage=True)
    unidentified = DataValidation(type="list", formula1='"ya"', allow_blank=True, error="Isi 'ya' atau kosongkan.", showErrorMessage=True,
                                  promptTitle="Tidak membahas 4 aspek?", prompt="Isi 'ya' dan kosongkan keempat kolom aspek.",
                                  showInputMessage=True)
    sheet.add_data_validation(sentiment)
    sheet.add_data_validation(unidentified)
    for offset, column in enumerate(label_columns):
        letter = sheet.cell(row=1, column=first_label + offset).column_letter
        sheet.column_dimensions[letter].width = 16 if column != "catatan" else 30
        if column in EDWARD_ASPECTS:
            sentiment.add(f"{letter}2:{letter}{last}")
        elif column == UNIDENTIFIED:
            unidentified.add(f"{letter}2:{letter}{last}")
    sheet.freeze_panes = "G2"
    sheet.auto_filter.ref = sheet.dimensions

    guide = workbook.create_sheet("pedoman")
    bold = Font(bold=True)
    guide.append(["CARA MENGISI"]); guide.cell(guide.max_row, 1).font = Font(bold=True, size=12)
    guide.append(["Kolom", "Cara mengisi"])
    for cell in guide[guide.max_row]:
        cell.font, cell.fill = bold, header_fill
    for row in FILL_ROWS:
        guide.append(list(row))
    guide.append([])
    guide.append(["CONTOH PENGISIAN"]); guide.cell(guide.max_row, 1).font = Font(bold=True, size=12)
    guide.append(["Teks"] + list(EDWARD_ASPECTS) + [UNIDENTIFIED])
    for cell in guide[guide.max_row]:
        cell.font, cell.fill = bold, header_fill
    for row in EXAMPLE_ROWS:
        guide.append(list(row))
    guide.append([])
    guide.append(["CONTOH LAIN"]); guide.cell(guide.max_row, 1).font = Font(bold=True, size=12)
    guide.append(["Teks"] + list(EDWARD_ASPECTS) + [UNIDENTIFIED])
    for cell in guide[guide.max_row]:
        cell.font, cell.fill = bold, header_fill
    from .annotation import GUIDE_EXAMPLES
    shown = {row[0] for row in EXAMPLE_ROWS}
    for text, pairs, _reason in GUIDE_EXAMPLES:
        if text in shown:
            continue
        given = dict(pairs)
        guide.append([text] + [given.get(a, "") for a in EDWARD_ASPECTS] + ["ya" if UNIDENTIFIED in given else ""])
    guide.append([])
    guide.append(["PEDOMAN SINGKAT"]); guide.cell(guide.max_row, 1).font = Font(bold=True, size=12)
    guide.append(["Label", "Artinya"])
    for cell in guide[guide.max_row]:
        cell.font, cell.fill = bold, header_fill
    for row in GUIDE_ROWS:
        guide.append(list(row))
    guide.column_dimensions["A"].width = 48
    for letter in "BCDEF":
        guide.column_dimensions[letter].width = 18
    for row in guide.iter_rows():
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    workbook.save(path)
    return path


def export_for_annotators(frame, base_path, annotators):
    """Satu berkas per anotator manusia agar pelabelan dilakukan secara independen."""
    base_path = Path(base_path)
    if not annotators:
        return [export_sheet(frame, base_path)]
    return [export_sheet(frame, base_path.with_name(f"{base_path.stem}_{_slug(name)}{base_path.suffix}")) for name in annotators]


def _slug(name):
    return "".join(ch if ch.isalnum() else "_" for ch in name.strip().lower()).strip("_") or "anotator"


def read_sheet(path):
    """Baca lembar yang sudah diisi menjadi pasangan aspek-sentimen; laporkan baris yang belum valid."""
    sheet = pd.read_excel(path, sheet_name="pelabelan", dtype=str).fillna("")
    records, problems = [], []
    for row in sheet.itertuples(index=False):
        values = dict(zip(sheet.columns, row))
        aspects = {a: values[a].strip().lower() for a in EDWARD_ASPECTS if values[a].strip()}
        is_unidentified = values[UNIDENTIFIED].strip().lower() == "ya"
        tweet_id = values["tweet_id"]
        if not aspects and not is_unidentified:
            problems.append((tweet_id, "belum dilabeli"))
            continue
        if is_unidentified and aspects:
            problems.append((tweet_id, "Tidak Teridentifikasi tidak boleh bersama aspek lain"))
            continue
        bad = [a for a, s in aspects.items() if s not in SENTIMENTS]
        if bad:
            problems.append((tweet_id, f"sentimen tidak sah pada {', '.join(bad)}"))
            continue
        pairs = [(UNIDENTIFIED, None)] if is_unidentified else sorted(aspects.items(), key=lambda p: EDWARD_ASPECTS.index(p[0]))
        for aspect, sentiment in pairs:
            records.append({"tweet_id": tweet_id, "aspect": aspect, "sentiment": sentiment,
                            "label": aspect if sentiment is None else f"{aspect}-{sentiment}"})
    return pd.DataFrame(records, columns=["tweet_id", "aspect", "sentiment", "label"]), problems


__all__ = ["day_range", "collect_day", "fetch_day_tweets", "export_sheet", "read_sheet", "settings"]
