"""Pelabelan ABSA dengan tiga LLM.

Anotator (kunci di database tetap "groq", "gemini", "qwen"):
- groq   : Gemini 3.5 Flash melalui Gemini API (GROQ_MODEL; nama model berawalan "gemini")
- gemini : Google Gemma 4 31B melalui Gemini API / Google AI Studio (GEMINI_MODEL)
- qwen   : Qwen 3.8 27B melalui API Groq (QWEN_MODEL)

Pedoman LLM (GUIDELINE_BODY) disusun dari pedoman anotator manusia (data/pedoman_anotasi_manusia.docx),
lalu ditambah langkah relevansi dan aturan pembeda dari hasil uji coba. LLM menjawab dalam JSON,
sedangkan manusia mengisi kolom Excel.

Beberapa unggahan dikirim dalam satu permintaan (ANNOTATION_BATCH_SIZE) agar pedoman cukup
dikirim sekali dan kuota token gratis lebih awet. Setiap unggahan tetap dinilai sendiri-sendiri.
"""
import copy
import hashlib
import json
import re
import time

from .settings import ASPECTS, EDWARD_ASPECTS, SENTIMENTS, UNIDENTIFIED, settings

# ---------------------------------------------------------------------------------------------
# Pedoman. Isinya sama dengan dokumen Word "Pedoman Anotasi ABSA" dan lembar "pedoman" di Excel.
# Bila pedoman berubah, ubah dokumen, lembar Excel, dan teks ini bersamaan lalu anotasi ulang.
# ---------------------------------------------------------------------------------------------

GUIDELINE_BODY = """
Anda adalah anotator penelitian opini publik terhadap pelaksanaan kebijakan pemerintah Indonesia
di platform X. Setiap unggahan diberi aspek yang dibahas beserta sentimennya.

DUA LANGKAH
Kerjakan setiap unggahan dalam dua langkah berurutan.
Langkah 1 menentukan apakah unggahan relevan. Langkah 2 menentukan aspek dan sentimen, hanya untuk unggahan yang relevan.

LANGKAH 1: RELEVANSI
Unggahan relevan (relevan = true) bila KEDUA syarat ini terpenuhi:
a. Menyebut hal konkret tentang pelaksanaan kebijakan atau program: informasi atau sosialisasinya; dana, barang, fasilitas, makanan, harga, atau besaran bantuan; perilaku petugas atau pejabat pelaksana; prosedur, syarat, data penerima, jadwal, atau cakupan.
b. Berisi penilaian, keluhan, pujian, pertanyaan, atau fakta tentang hal konkret tersebut.
Unggahan tidak relevan (relevan = false) bila:
- hanya menyebut nama program tanpa hal konkret pada butir a;
- candaan, cerita pribadi, atau obrolan teknis produk tanpa menilai pelaksanaan (kecuali menyebut masalah konkret seperti keracunan, menu, harga, atau anggaran);
- dukungan, penolakan, makian, atau hinaan umum tanpa menyebut hal konkret pada butir a;
- janji, slogan, atau promosi tanpa fakta pelaksanaan;
- topik di luar kebijakan, atau balasan layanan pelanggan akun resmi.
Uji penentu: bila ragu, coba tunjuk kata atau frasa di teks yang menjadi hal konkret pada butir a. Bila tidak ada yang bisa ditunjuk, relevan = false.
Unggahan yang tidak relevan diberi label Tidak Teridentifikasi. Unggahan yang relevan wajib diberi minimal satu dari empat aspek pertama.

LANGKAH 2: ASPEK DAN SENTIMEN (hanya untuk unggahan relevan)
LIMA KATEGORI
Saat membaca unggahan, tanyakan: sebenarnya yang dipersoalkan apa? Jawabannya menentukan aspek.

1. Komunikasi: "Informasinya bagaimana?"
Pilih bila yang dibahas adalah cara pemerintah memberi tahu masyarakat.
- Contoh topik: sosialisasi, kejelasan pengumuman, penjelasan atau klaim pejabat, informasi yang jelas, membingungkan, atau saling bertentangan.
- Bukan aspek ini bila: pejabat dituduh bohong atau cari muka (itu Disposisi), atau aturannya sendiri yang rumit (itu Struktur Birokrasi).
- Contoh: "Kata menteri BBM nggak naik, seminggu kemudian naik." -> negatif

2. Sumber Daya: "Apa dan berapa banyak yang diberikan?"
Pilih bila yang dibahas adalah uang, barang, atau fasilitas yang disediakan, baik jumlahnya maupun mutunya.
- Contoh topik: anggaran, besar bantuan atau subsidi, besar UMP, stok BBM, alat pemadam dan jumlah petugas, rasa dan gizi makanan MBG.
- Bukan aspek ini bila: yang dibahas siapa yang dapat atau kapan cairnya (itu Struktur Birokrasi).
- Contoh: "Bansosnya sedikit banget, cuma 5 kg beras." -> negatif

3. Disposisi: "Bagaimana sikap dan kelakuan pelaksananya?"
Pilih bila yang dibahas adalah orang yang menjalankan kebijakan: jujur atau tidak, peduli atau tidak, serius atau tidak.
- Contoh topik: korupsi, pungli, bantuan dipotong, petugas lalai atau lamban, pencitraan, program dipakai untuk kampanye, juga pujian untuk petugas yang berdedikasi.
- Bukan aspek ini bila: kesalahannya karena sistem atau data, tanpa ada orang yang sengaja atau lalai (itu Struktur Birokrasi).
- Contoh: "Dana Kopdes baru cair udah dipotong oknum desa." -> negatif

4. Struktur Birokrasi: "Aturan dan prosesnya bagaimana?"
Pilih bila yang dibahas adalah sistem dan prosedur: cara daftar, syarat, pendataan, jadwal, dan pembagian tugas.
- Contoh topik: data penerima (DTSEN, desil), bantuan salah sasaran karena data, syarat dan alur daftar, bantuan telat cair, verifikasi, koordinasi antarinstansi, izin.
- Bukan aspek ini bila: yang dibahas jumlah atau mutu bantuannya (itu Sumber Daya).
- Contoh: "Udah tiga bulan BSU belum cair, katanya masih verifikasi." -> negatif

5. Tidak Teridentifikasi: "Tidak membahas empat hal di atas"
Pilih bila unggahan tidak membahas informasi, sumber daya, sikap pelaksana, maupun prosedur.
- Contoh topik: doa atau harapan umum, "tolak" atau "dukung" tanpa alasan, ajakan ideologis, candaan, balasan layanan pelanggan akun resmi, topik di luar kebijakan.
- Contoh: "Semoga amanah.", "Tolak PPN 12%!!!", "Khilafah solusi karhutla!" -> Tidak Teridentifikasi

SENTIMEN
Sentimen dinilai terhadap aspeknya, bukan terhadap tokoh atau partainya.
- positif: memuji, mendukung, berterima kasih, puas.
- negatif: mengkritik, mengeluh, khawatir, menuntut perbaikan, menyindir. Sarkasme dan pertanyaan retoris termasuk negatif.
- netral: berita, data, pengumuman, atau pertanyaan biasa tanpa sikap. Aspeknya tetap ditentukan dari isi yang diberitakan.

SATU KOMENTAR, LEBIH DARI SATU ASPEK
Beri beberapa aspek pada unggahan yang sama, masing-masing dengan sentimennya sendiri. Sentimennya boleh berbeda.
1. Aspek kedua diisi hanya bila dinilai jelas dalam kalimat atau klausa tersendiri. Pada contoh "Dana MBG dikorupsi lagi!", kata "dana" tidak otomatis menjadi Sumber Daya karena yang dinilai perilaku pelaksana.
2. Satu aspek hanya satu sentimen.
3. Bila ada aspek yang diisi, Tidak Teridentifikasi tidak dipakai.
4. Ragu apakah aspek kedua dibahas? Jangan diisi.

KALAU RAGU
1. Pilih aspek yang paling menjadi pokok bahasan. Aspek lain hanya dipilih bila dinilai jelas dalam kalimat tersendiri.
2. Bantuan kurang atau jelek -> Sumber Daya. Bantuan telat cair atau salah sasaran karena data -> Struktur Birokrasi.
3. Pernyataan pejabat membingungkan -> Komunikasi. Pejabat dituduh bohong, curang, atau pencitraan -> Disposisi.
4. Tidak tahu cara daftar karena tidak ada sosialisasi -> Komunikasi. Syarat daftarnya rumit -> Struktur Birokrasi.
5. Sentimen campur dalam satu aspek -> pilih yang paling kuat. Kalau seimbang -> netral.

ATURAN PEMBEDA (klarifikasi dari kasus yang sering tertukar)
1. Masalah konkret tetap dinilai walaupun bercanda: bila unggahan menyebut masalah konkret program, yaitu keracunan, menu atau mutu makanan, gizi, anggaran, harga, gaji, atau besar bantuan, pilih Sumber Daya, walaupun nadanya bercanda, menyindir, atau membandingkan. Sentimennya mengikuti sikap terhadap masalah itu (menyindir atau mengeluh -> negatif).
   Hanya menyebut, tidak menilai: unggahan yang sekadar menyebut nama program (misalnya "makan MBG dulu", "Kopdes apaan") tanpa menyebut masalah konkret di atas, tanpa menilai informasi, sikap pelaksana, maupun prosedur -> Tidak Teridentifikasi.
2. Berita, pengumuman, promosi, dan hasil survei tidak otomatis Komunikasi. Tentukan aspek dari isi yang diberitakan: anggaran atau barang -> Sumber Daya, jadwal atau prosedur -> Struktur Birokrasi, perilaku pejabat -> Disposisi. Komunikasi hanya dipilih bila unggahan secara tegas membahas cara pemerintah menyampaikan informasi: jelas atau tidak, konsisten atau tidak, ada atau tidak sosialisasinya, atau informasi ditutupi atau diturunkan (take down). Menyebut ucapan seseorang, ceramah, atau kegiatan penerangan tanpa menilai cara penyampaiannya bukan Komunikasi. Bila ragu antara Komunikasi dan aspek lain, pilih aspek lain.
3. Kritik atau pujian umum terhadap kebijakan, pemerintah, atau presiden (misalnya "programnya lebih banyak mudaratnya", "tutup saja programnya") bukan Disposisi. Disposisi hanya dipilih bila unggahan menilai sikap atau perilaku pelaksana: korupsi, pungli, lalai, tidak serius, pencitraan, atau dedikasi petugas. Kritik umum tanpa menyebut salah satu aspek -> Tidak Teridentifikasi.
4. Struktur Birokrasi hanya dipilih bila prosedur, syarat, pendataan, jadwal, verifikasi, atau koordinasi disebut dengan jelas. Isi kebijakan secara umum (misalnya larangan impor atau kewajiban tertentu) tanpa membahas proses pelaksanaannya bukan Struktur Birokrasi.
5. Cakupan dan tanggungan (siapa atau apa yang ditanggung, misalnya "tidak ditanggung BPJS", "korban harus ditanggung", hak kepesertaan) -> Struktur Birokrasi, karena menyangkut ketentuan program, bukan jumlah dana.
6. Di luar pelaksanaan kebijakan: unggahan yang hanya memakai nama program sebagai bahan candaan (misalnya soal pemain bola atau artis), cerita pribadi sehari-hari, atau obrolan teknis tentang produknya (misalnya beda oktan Pertalite dan Pertamax) tanpa menilai pelaksanaan kebijakan -> Tidak Teridentifikasi. Pengecualian: bila menyebut masalah konkret pada aturan 1 (keracunan, menu, harga, anggaran), tetap Sumber Daya.
7. Makian atau hinaan kepada pejabat tanpa hal konkret pada Langkah 1 butir a tidak relevan. Bila makian disertai hal konkret tentang perilaku pelaksana (misalnya lamban, tidak peduli, korupsi), unggahan relevan dan aspeknya Disposisi.
8. Pernyataan, janji, slogan, atau promosi pemerintah dan pendukungnya (misalnya "pemerintah berkomitmen mengusut tuntas", "program ini hadir untuk generasi sehat") tanpa fakta pelaksanaan -> Tidak Teridentifikasi. Bila memuat fakta pelaksanaan (anggaran, jadwal, jumlah penerima, tindakan yang sudah dilakukan), aspek mengikuti isi fakta itu.

ATURAN KERJA
- Nilai dari teks saja. Jangan menebak isi tautan, gambar, utas, atau profil akun.
- Nilai setiap unggahan sendiri-sendiri; unggahan lain dalam daftar tidak memengaruhi labelnya.

CARA MENJAWAB (pengganti kolom Excel pada anotator manusia)
- Setiap aspek yang dibahas ditulis sebagai {"aspect": "<aspek>", "sentiment": "<positif|negatif|netral>"}; aspek yang tidak dibahas tidak ditulis.
- Tidak Teridentifikasi ditulis sebagai {"aspect": "Tidak Teridentifikasi", "sentiment": "netral"}; sentimennya diabaikan dan tidak boleh digabung dengan aspek lain.
- Setiap unggahan wajib memiliki minimal satu label.
""".strip()

# Contoh dari dokumen pedoman: (teks, pasangan aspek-sentimen, alasan pada kolom "Kenapa" atau None).
# Dipakai bersama oleh prompt LLM, lembar pedoman Excel, dan dokumen Word.
GUIDE_EXAMPLES = [
    # Contoh pengisian
    ("Info pencairan BSU jelas banget, lengkap sama cara ceknya", [("Komunikasi", "positif")], None),
    ("Pertalite kosong lagi di tiga SPBU", [("Sumber Daya", "negatif")], None),
    ("Datanya kacau, yang mampu dapat bansos, petugasnya juga main pungli",
     [("Disposisi", "negatif"), ("Struktur Birokrasi", "negatif")], None),
    ("Semoga program ini lancar dan amanah", [(UNIDENTIFIED, None)], None),
    # Satu contoh untuk setiap aspek dan sentimen
    ("Kata menteri BBM nggak naik, seminggu kemudian naik. Mana yang bener?", [("Komunikasi", "negatif")], "Pernyataan pejabat berubah-ubah."),
    ("Akhirnya ada penjelasan resmi soal desil, jadi paham kenapa nggak dapat bansos lagi.", [("Komunikasi", "positif")], "Puas dengan kejelasan informasi."),
    ("Pemerintah akan menggelar sosialisasi MBG ke sekolah-sekolah mulai pekan depan.", [("Komunikasi", "netral")], "Berita tentang kegiatan sosialisasi, tanpa sikap."),
    ("UMP naik cuma 50 ribu, buat beli beras aja nggak cukup.", [("Sumber Daya", "negatif")], "Besaran upah dinilai kurang."),
    ("Menu MBG hari ini lengkap dan enak, anak jadi semangat sarapan.", [("Sumber Daya", "positif")], "Puas dengan mutu makanan."),
    ("1,2 juta warga Lampung dapat bantuan pangan 30 kg beras.", [("Sumber Daya", "netral")], "Data jumlah bantuan."),
    ("Dana Kopdes baru cair udah dipotong oknum desa.", [("Disposisi", "negatif")], "Perilaku curang pelaksana."),
    ("Salut sama petugas Manggala Agni, tiga hari nggak pulang demi padamkan api.", [("Disposisi", "positif")], "Memuji dedikasi petugas."),
    ("KPK periksa pejabat dinas terkait pengadaan MBG.", [("Disposisi", "netral")], "Berita soal integritas pelaksana, tanpa sikap."),
    ("Udah tiga bulan BSU belum cair, katanya masih verifikasi.", [("Struktur Birokrasi", "negatif")], "Prosedur dan jadwal pencairan."),
    ("Daftar BPJS sekarang cuma 10 menit lewat aplikasi.", [("Struktur Birokrasi", "positif")], "Memuji alur pendaftaran."),
    ("Pencairan BSU tahap 3 dijadwalkan pekan depan.", [("Struktur Birokrasi", "netral")], "Informasi jadwal."),
    # Satu komentar, lebih dari satu aspek
    ("Gajinya kecil, daftar BSU-nya pun ribet banget.", [("Sumber Daya", "negatif"), ("Struktur Birokrasi", "negatif")], "Dua hal dinilai dalam kalimat terpisah."),
    ("Menu MBG enak, tapi pembagiannya sering telat.", [("Sumber Daya", "positif"), ("Struktur Birokrasi", "negatif")], None),
    ("Info pencairannya jelas, tapi datanya masih banyak yang salah.", [("Komunikasi", "positif"), ("Struktur Birokrasi", "negatif")], None),
    ("Dana MBG dikorupsi lagi!", [("Disposisi", "negatif")],
     "Kata \"dana\" tidak otomatis menjadi Sumber Daya karena yang dinilai perilaku pelaksana."),
    # Kasus yang sering membingungkan
    ("Mantap, bansos cair pas lebaran udah lewat \U0001F44F", [("Struktur Birokrasi", "negatif")], "Sarkasme soal jadwal pencairan."),
    ("Kok bisa sih tetangga punya mobil masih dapat PKH?", [("Struktur Birokrasi", "negatif")], "Pertanyaan retoris soal data penerima."),
    ("Syarat daftar BSU apa aja ya?", [("Struktur Birokrasi", "netral")], "Pertanyaan biasa, tidak menyindir."),
    ("Semoga pencairannya nggak telat lagi kayak kemarin.", [("Struktur Birokrasi", "negatif")], "Harapan yang menyiratkan masalah jadwal."),
    ("Kemensos umumkan pendaftaran usulan DTSEN dibuka mulai Senin.", [("Struktur Birokrasi", "netral")], "Pengumuman berisi jadwal dan prosedur, jadi aspeknya dari isi, bukan Komunikasi."),
    ("Bansosnya sedikit banget, cuma 5 kg beras.", [("Sumber Daya", "negatif")], "Jumlah bantuan, bukan prosedurnya."),
    ("Pak Menteri bilang data sudah valid, padahal jelas-jelas bohong.", [("Disposisi", "negatif")], "Menuduh pejabat berbohong."),
    ("Khilafah solusi karhutla!", [(UNIDENTIFIED, None)], "Ajakan ideologis, tidak membahas aspek."),
    ("Hai Sahabat, DM sudah kami balas ya.", [(UNIDENTIFIED, None)], "Balasan layanan pelanggan akun resmi."),
    # Aturan pembeda
    ("Ada beras MBG lho, wkwk.", [(UNIDENTIFIED, None)], "Hanya menyebut barang program sambil bercanda, tanpa menilai."),
    ("Keracunan MBG lagi, udah kayak jadwal rutin \U0001F62D", [("Sumber Daya", "negatif")], "Menyebut masalah konkret (keracunan) walaupun bercanda."),
    ("Masakanku masih lebih baik dari MBG, nggak ada yang sampai sakit.", [("Sumber Daya", "negatif")], "Membandingkan mutu makanan; masalah konkret tetap dinilai."),
    ("Bentar, makan MBG dulu.", [(UNIDENTIFIED, None)], "Hanya menyebut program, tanpa masalah konkret."),
    ("Korban karhutla tidak ditanggung BPJS, harus berobat ke mana?", [("Struktur Birokrasi", "negatif")], "Cakupan tanggungan program."),
    ("Isu karhutla sengaja ditutupi, beritanya di-take down terus.", [("Komunikasi", "negatif")], "Informasi ditutupi pemerintah."),
    ("Ceramah penerangan hari ini membahas kampanye internet aman.", [(UNIDENTIFIED, None)], "Hanya menyebut kegiatan penerangan tanpa menilai cara penyampaiannya."),
    ("Pemain timnas aja pasti nolak kalau disuruh makan MBG, wkwk.", [(UNIDENTIFIED, None)], "Candaan memakai nama program tanpa masalah konkret dan tanpa menilai pelaksanaan."),
    ("Pertamax sama Pertalite bedanya cuma di angka oktan, bahan bakunya sama.", [(UNIDENTIFIED, None)], "Obrolan teknis produk, bukan penilaian pelaksanaan kebijakan subsidi."),
    ("Menteri goblok, bubarin aja kementeriannya!", [(UNIDENTIFIED, None)], "Makian tanpa menyebut perilaku dalam menjalankan kebijakan."),
    ("Banjir dan karhutla di mana-mana, pejabatnya malah sibuk bahas pemilu, nggak ada rasa urgensi.", [("Disposisi", "negatif")], "Makian disertai perilaku: tidak serius menangani."),
    ("Pemerintah berkomitmen menuntaskan program ini demi generasi emas 2045.", [(UNIDENTIFIED, None)], "Janji atau slogan tanpa fakta pelaksanaan."),
    ("Pemerintah sudah menyalurkan bantuan 30 kg beras ke 1,2 juta keluarga.", [("Sumber Daya", "netral")], "Pernyataan pemerintah yang memuat fakta pelaksanaan."),
    ("Survei: kepuasan publik terhadap Prabowo capai 79 persen.", [(UNIDENTIFIED, None)], "Berita survei, tidak membahas pelaksanaan kebijakan tertentu."),
    ("Anggaran Kopdes sudah siap, tapi cairnya bertahap sesuai progres dan verifikasi.", [("Struktur Birokrasi", "netral")], "Berita prosedur pencairan; bukan Komunikasi walaupun berupa pengumuman."),
    ("Programnya lebih banyak mudaratnya daripada manfaatnya.", [(UNIDENTIFIED, None)], "Kritik umum tanpa menyebut aspek; bukan Disposisi."),
    ("Kalau mau legowo, tutup saja MBG dan alihkan anggarannya ke rakyat.", [("Sumber Daya", "negatif")], "Yang dinilai penggunaan anggaran; kritik ke presiden tidak otomatis Disposisi."),
]


def _labels_json(pairs):
    return [{"aspect": a, "sentiment": s or "netral"} for a, s in pairs]


def _example_block():
    lines = ["CONTOH (sama dengan contoh di pedoman anotator manusia)"]
    for text, pairs, reason in GUIDE_EXAMPLES:
        lines.append(f"Unggahan: {text}")
        relevan = "false" if pairs[0][0] == UNIDENTIFIED else "true"
        lines.append(f"Relevan: {relevan}; Label: {json.dumps(_labels_json(pairs), ensure_ascii=False)}")
        if reason:
            lines.append(f"Alasan: {reason}")
    return "\n".join(lines)


GUIDELINE = GUIDELINE_BODY + "\n\n" + _example_block()
# Versi pedoman berubah otomatis bila teks berubah, sehingga hasil anotasi lama tidak tercampur.
GUIDELINE_VERSION = "2026-11-16-" + hashlib.sha1(GUIDELINE.encode("utf-8")).hexdigest()[:8]

LABELS_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "aspect": {"type": "string", "enum": list(ASPECTS)},
            "sentiment": {"type": "string", "enum": list(SENTIMENTS)},
        },
        "required": ["aspect", "sentiment"],
        "additionalProperties": False,
    },
}
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "relevan": {"type": "boolean"}, "labels": LABELS_SCHEMA},
                "required": ["id", "relevan", "labels"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}


def build_prompt(texts):
    """Prompt untuk satu atau beberapa unggahan; setiap unggahan diberi nomor id."""
    if isinstance(texts, str):
        texts = [texts]
    posts = "\n".join(f"[{i}] {' '.join(str(t).split())[:1000]}" for i, t in enumerate(texts, start=1))
    return (f"{GUIDELINE}\n\nSekarang beri label pada {len(texts)} unggahan berikut. Nilai setiap unggahan "
            "sendiri-sendiri dengan pedoman di atas.\n"
            f"{posts}\n\n"
            'Jawab hanya dengan JSON: {"results":[{"id":<nomor unggahan>,"relevan":<true|false>,"labels":[{"aspect":"<aspek>",'
            '"sentiment":"<sentimen>"}]}]}. Tentukan "relevan" (Langkah 1) sebelum "labels" (Langkah 2). '
            'Bila relevan false, labels berisi Tidak Teridentifikasi saja. Sertakan semua nomor unggahan, masing-masing satu kali.')


def _extract_json(raw):
    """Ambil objek JSON dari jawaban model, termasuk bila dibungkus ``` atau ada teks lain."""
    if not isinstance(raw, str):
        return raw
    text = raw.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        return json.loads(text[start:end + 1])


def split_batch_response(raw, count):
    """Pecah jawaban gabungan menjadi jawaban per unggahan berformat {"labels": [...]}.

    Unggahan yang tidak ada di jawaban atau muncul lebih dari sekali mendapat {"error": ...}
    sehingga ditandai gagal dan dianotasi ulang pada proses berikutnya.
    """
    payload = _extract_json(raw)
    if isinstance(payload, dict) and "labels" in payload and count == 1 and "results" not in payload:
        payload = {"results": [{"id": 1, "labels": payload["labels"]}]}
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        raise ValueError("Jawaban tidak memiliki daftar results")
    found = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        try:
            number = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        labels = item.get("labels")
        # Langkah 1 menentukan: unggahan tidak relevan selalu Tidak Teridentifikasi.
        if item.get("relevan") is False:
            labels = [{"aspect": UNIDENTIFIED, "sentiment": "netral"}]
        found.setdefault(number, []).append((labels, item.get("relevan")))
    answers = []
    for number in range(1, count + 1):
        labels = found.get(number)
        if not labels:
            answers.append({"error": f"unggahan nomor {number} tidak ada di jawaban"})
        elif len(labels) > 1:
            answers.append({"error": f"unggahan nomor {number} muncul lebih dari sekali"})
        else:
            answer = {"labels": labels[0][0]}
            if labels[0][1] is not None:
                answer["relevan"] = labels[0][1]
            answers.append(answer)
    return answers


def validate_annotation(raw):
    """Validasi keluaran LLM; kembalikan (pairs, error).

    Tidak Teridentifikasi disimpan sebagai (Tidak Teridentifikasi, None) karena tidak memiliki
    sentimen dan tidak boleh muncul bersama aspek lain.
    """
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(payload, dict):
            raise ValueError("Output bukan JSON object")
        labels = payload["labels"]
        if not isinstance(labels, list) or not labels:
            raise ValueError("labels harus berupa list tidak kosong")
        pairs, seen = [], set()
        for item in labels:
            if not isinstance(item, dict):
                raise ValueError("Setiap label harus berupa object")
            aspect = str(item["aspect"]).strip()
            if aspect not in ASPECTS:
                raise ValueError(f"Aspek tidak sah: {aspect}")
            if aspect in seen:
                raise ValueError(f"Aspek ganda: {aspect}")
            seen.add(aspect)
            if aspect == UNIDENTIFIED:
                pairs.append((aspect, None))
                continue
            sentiment = str(item.get("sentiment") or "").strip().lower()
            if sentiment not in SENTIMENTS:
                raise ValueError(f"Sentimen tidak sah: {sentiment}")
            pairs.append((aspect, sentiment))
        if UNIDENTIFIED in seen and len(seen) > 1:
            raise ValueError("Tidak Teridentifikasi tidak boleh bersama aspek utama")
        return sorted(pairs, key=lambda pair: ASPECTS.index(pair[0])), None
    except (TypeError, KeyError, ValueError, json.JSONDecodeError) as exc:
        return [], str(exc)


def pair_label(aspect, sentiment):
    """Label aspek-sentimen; Tidak Teridentifikasi tanpa sentimen."""
    return aspect if aspect == UNIDENTIFIED or not sentiment else f"{aspect}-{sentiment}"




# Pemanggilan API: rotasi API key, jeda saat rate limit per menit, berhenti saat kuota harian habis ----

class QuotaExhausted(RuntimeError):
    """Semua API key suatu layanan sudah habis kuota hariannya atau tidak valid."""


def _keys(raw_keys, service):
    keys = [key.strip() for key in (raw_keys or "").split(",") if key.strip()]
    if not keys:
        raise ValueError(f"{service} API key tidak ditemukan di .env")
    return keys


def _matches(exc, words):
    message = str(exc).lower()
    return any(word in message for word in words)


def _is_auth_problem(exc):
    return _matches(exc, ("401", "403", "invalid api key", "invalid_api_key", "unauthorized", "unauthenticated",
                          "permission denied", "api key not valid"))


def _is_rate_limit(exc):
    return _matches(exc, ("429", "rate limit", "rate_limit", "quota", "too many requests", "resource exhausted",
                          "resource_exhausted"))


def _is_daily_limit(exc):
    return _matches(exc, ("per day", "perday", "(tpd)", "(rpd)", "tokens per day", "requests per day", "daily"))


def _is_too_large(exc):
    return _matches(exc, ("413", "request too large", "request_too_large", "context length", "reduce your message"))


def _is_transient(exc):
    return _matches(exc, ("500", "502", "503", "504", "internal server error", "bad gateway", "service unavailable",
                          "gateway timeout", "connection error", "connecterror", "timed out", "timeout", "overloaded"))


def retry_after_seconds(exc, default=20.0):
    """Lama tunggu dari pesan rate limit Groq ("try again in 7.5s") atau Gemini ("retryDelay": "30s")."""
    message = str(exc)
    match = re.search(r"try again in\s+(?:(\d+)m)?\s*([\d.]+)\s*(ms|s)?", message, re.IGNORECASE)
    if match:
        minutes = float(match.group(1) or 0)
        value = float(match.group(2))
        value = value / 1000 if (match.group(3) or "s").lower() == "ms" else value
        return minutes * 60 + value + 1
    match = re.search(r"retry[_ ]?delay\W+(\d+(?:\.\d+)?)s", message, re.IGNORECASE) or \
        re.search(r"retry in\s+([\d.]+)\s*s", message, re.IGNORECASE)
    if match:
        return float(match.group(1)) + 1
    return default


class _KeyRing:
    """Kelola beberapa API key per layanan.

    - Key tidak valid atau kuota hariannya habis dinonaktifkan untuk sisa proses.
    - Rate limit per menit: pindah ke key lain; bila semua key sedang dibatasi, tunggu lalu ulangi.
    - Gangguan server sementara: ulangi sampai ANNOTATION_MAX_ATTEMPTS.
    """

    def __init__(self, service, raw_keys_getter):
        self.service, self.raw_keys_getter, self.index, self.disabled = service, raw_keys_getter, 0, set()

    def call(self, request):
        keys = _keys(self.raw_keys_getter(), self.service)
        attempts = max(1, int(settings.annotation_max_attempts))
        max_wait = max(0, int(settings.annotation_max_wait_seconds))
        failures, waited, limited, last_error = 0, 0.0, set(), None
        while True:
            available = [i for i in range(len(keys)) if i not in self.disabled]
            if not available:
                raise QuotaExhausted(f"Semua API key {self.service} tidak dapat dipakai (kuota harian habis atau "
                                     f"key tidak valid). Jalankan ulang nanti. Error terakhir: {last_error}")
            if self.index not in available:
                self.index = available[0]
            try:
                content = request(keys[self.index])
                if not content:
                    raise ValueError(f"{self.service} mengembalikan response kosong")
                return content
            except Exception as exc:  # noqa: BLE001 - jenis error berbeda tiap SDK
                last_error = exc
                if _is_too_large(exc):
                    raise
                if _is_auth_problem(exc) or (_is_rate_limit(exc) and _is_daily_limit(exc)):
                    self.disabled.add(self.index)
                    continue
                if _is_rate_limit(exc):
                    limited.add(self.index)
                    others = [i for i in available if i not in limited]
                    if others:
                        self.index = others[0]
                        continue
                    pause = retry_after_seconds(exc)
                    if waited + pause > max_wait:
                        raise RuntimeError(f"{self.service} terus terkena rate limit setelah menunggu {int(waited)} detik: {exc}") from exc
                    print(f"[{self.service}] rate limit, menunggu {pause:.0f} detik...", flush=True)
                    time.sleep(pause)
                    waited += pause
                    limited.clear()
                    continue
                failures += 1
                if _is_transient(exc) and failures < attempts:
                    position = available.index(self.index)
                    self.index = available[(position + 1) % len(available)]
                    time.sleep(min(30 * 2 ** (failures - 1), 120))  # 30, 60, 120 detik: beri server waktu pulih
                    continue
                raise


def _timeout():
    return max(5, int(settings.annotation_timeout_seconds))


def _unsupported_schema(exc):
    return _matches(exc, ("json_schema", "response_format", "response_schema", "json mode", "structured output",
                          "not supported", "unsupported"))


def _groq_request(model, reasoning_effort=""):
    def request(api_key, prompt):
        from groq import Groq
        client = Groq(api_key=api_key, timeout=_timeout(), max_retries=0)
        options = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0}
        if reasoning_effort:
            options["reasoning_effort"] = reasoning_effort
        schema_format = {"type": "json_schema", "json_schema": {"name": "absa_annotation", "strict": True, "schema": RESPONSE_SCHEMA}}
        try:
            response = client.chat.completions.create(response_format=schema_format, **options)
        except Exception as exc:  # noqa: BLE001
            if _is_rate_limit(exc) or not _unsupported_schema(exc):
                raise
            # Model yang belum mendukung json_schema: pakai mode JSON biasa, skema tetap divalidasi setelahnya.
            response = client.chat.completions.create(response_format={"type": "json_object"}, **options)
        return response.choices[0].message.content
    return request


def _gemini_schema():
    # Gemini API tidak menerima additionalProperties; salin agar skema Groq tidak ikut berubah.
    schema = copy.deepcopy(RESPONSE_SCHEMA)

    def strip(node):
        if isinstance(node, dict):
            node.pop("additionalProperties", None)
            for value in node.values():
                strip(value)
        elif isinstance(node, list):
            for value in node:
                strip(value)
    strip(schema)
    return schema


def _gemini_request(api_key, prompt, model=None):
    model = model or settings.gemini_model
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=_timeout() * 1000))
    try:
        response = client.models.generate_content(
            model=model, contents=prompt,
            config=types.GenerateContentConfig(temperature=0, response_mime_type="application/json",
                                               response_schema=_gemini_schema()),
        )
    except Exception as exc:  # noqa: BLE001
        if _is_rate_limit(exc) or not _unsupported_schema(exc):
            raise
        # Sebagian model Gemma belum mendukung keluaran berskema: minta JSON lewat prompt saja.
        response = client.models.generate_content(
            model=model, contents=prompt, config=types.GenerateContentConfig(temperature=0))
    return response.text


_RINGS = {
    "groq": _KeyRing("GROQ", lambda: settings.groq_api_key),
    "gemini": _KeyRing("GEMINI", lambda: settings.gemini_api_key),
    # Qwen memakai API Groq dengan key yang sama; kuota per model terpisah.
    "qwen": _KeyRing("QWEN (Groq)", lambda: settings.groq_api_key),
}


def _uses_gemini_api(annotator):
    """Slot "groq" boleh diisi model Gemini (GROQ_MODEL=gemini-...); kunci database tetap "groq"."""
    return annotator == "groq" and settings.groq_model.startswith("gemini")


# Slot "groq" yang memakai model Gemini punya ring sendiri: kuota dihitung per model, sehingga
# key yang habis kuotanya untuk model itu tidak boleh ikut menonaktifkan key untuk Gemma.
_RINGS["groq_gemini"] = _KeyRing("GEMINI (slot groq)", lambda: settings.gemini_api_key)


def _ring_for(annotator):
    return _RINGS["groq_gemini"] if _uses_gemini_api(annotator) else _RINGS[annotator]


def _request_for(annotator):
    if _uses_gemini_api(annotator):
        return lambda key, prompt: _gemini_request(key, prompt, settings.groq_model)
    if annotator == "groq":
        return _groq_request(settings.groq_model, settings.groq_reasoning_effort)
    if annotator == "qwen":
        return _groq_request(settings.qwen_model, settings.qwen_reasoning_effort)
    if annotator == "gemini":
        return _gemini_request
    raise ValueError(f"Anotator tidak dikenal: {annotator}")


def annotator_model(annotator):
    return {"groq": settings.groq_model, "gemini": settings.gemini_model, "qwen": settings.qwen_model}[annotator]


def annotator_signature(annotator):
    """(model, versi pedoman) yang menandai hasil anotasi di database."""
    return annotator_model(annotator), GUIDELINE_VERSION


def annotate_batch(annotator, texts):
    """Anotasi beberapa unggahan dalam satu permintaan; kembalikan jawaban mentah per unggahan.

    Bila permintaan terlalu besar untuk batas token, batch dibelah dua sampai muat.
    Error QuotaExhausted diteruskan agar proses berhenti dan bisa dilanjutkan nanti.
    """
    texts = list(texts)
    if not texts:
        return []
    prompt = build_prompt(texts)
    request = _request_for(annotator)
    try:
        raw = _ring_for(annotator).call(lambda key: request(key, prompt))
    except QuotaExhausted:
        raise
    except Exception as exc:  # noqa: BLE001
        if _is_too_large(exc) and len(texts) > 1:
            middle = len(texts) // 2
            return annotate_batch(annotator, texts[:middle]) + annotate_batch(annotator, texts[middle:])
        raise
    try:
        return split_batch_response(raw, len(texts))
    except (ValueError, json.JSONDecodeError) as exc:
        return [{"error": f"jawaban tidak dapat dibaca: {exc}", "raw": str(raw)[:2000]} for _ in texts]


def annotate_groq(text):
    """Slot groq: model GROQ_MODEL (dipakai Gemini 3.5 Flash) (satu unggahan)."""
    return annotate_batch("groq", [text])[0]


def annotate_gemini(text):
    """Gemma 4 31B melalui Gemini API (satu unggahan)."""
    return annotate_batch("gemini", [text])[0]


def annotate_qwen(text):
    """Qwen 3.8 27B melalui API Groq (satu unggahan)."""
    return annotate_batch("qwen", [text])[0]


ANNOTATOR_FUNCTIONS = {"groq": annotate_groq, "gemini": annotate_gemini, "qwen": annotate_qwen}

__all__ = ["validate_annotation", "pair_label", "annotate_batch", "annotate_groq", "annotate_gemini", "annotate_qwen",
           "ANNOTATOR_FUNCTIONS", "annotator_signature", "build_prompt", "GUIDELINE", "GUIDELINE_VERSION",
           "GUIDE_EXAMPLES", "QuotaExhausted", "EDWARD_ASPECTS"]
