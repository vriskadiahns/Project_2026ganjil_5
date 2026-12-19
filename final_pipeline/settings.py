"""Konfigurasi terpusat; semua credential dibaca dari environment/.env."""

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


load_dotenv()

# Empat aspek teori implementasi kebijakan George C. Edward III
# ditambah kategori untuk unggahan di luar keempat aspek tersebut.
EDWARD_ASPECTS = (
    "Komunikasi",
    "Sumber Daya",
    "Disposisi",
    "Struktur Birokrasi",
)
UNIDENTIFIED = "Tidak Teridentifikasi"
ASPECTS = EDWARD_ASPECTS + (UNIDENTIFIED,)

SENTIMENTS = (
    "positif",
    "negatif",
    "netral",
)

# Tiga slot anotator LLM: "groq" = Gemini 3.5 Flash (Gemini API), "gemini" = Gemma 4 31B (Gemini API),
# "qwen" = Qwen 3.8 27B (Groq API).
ANNOTATORS = ("groq", "gemini", "qwen")


def _env(name, default):
    return os.getenv(name, default)


@dataclass(frozen=True)
class Settings:
    database_url: str = _env("DATABASE_URL", "")
    db_schema: str = _env("PIPELINE_DB_SCHEMA", "public")

    blipbird_api_key: str = _env("BLIPBIRD_API_KEY", "").strip()
    twitter_api_key: str = _env("TWITTERAPI_KEY", "")

    # Bisa berisi beberapa API key yang dipisahkan koma, contoh GROQ_API_KEY=key1,key2.
    groq_api_key: str = _env("GROQ_API_KEY", "")
    gemini_api_key: str = _env("GEMINI_API_KEY", "")

    # Model tiap slot anotator. Nama model yang diawali "gemini" pada slot groq dipanggil lewat Gemini API.
    groq_model: str = _env("GROQ_MODEL", "gemini-3.5-flash")
    gemini_model: str = _env("GEMINI_MODEL", "gemma-4-31b-it")
    qwen_model: str = _env("QWEN_MODEL", "qwen/qwen3.8-27b")
    # Tingkat penalaran model reasoning di Groq (low/medium/high); kosong = bawaan model.
    groq_reasoning_effort: str = _env("GROQ_REASONING_EFFORT", "low")
    qwen_reasoning_effort: str = _env("QWEN_REASONING_EFFORT", "")

    annotation_timeout_seconds: int = int(_env("ANNOTATION_TIMEOUT_SECONDS", "60"))
    annotation_max_attempts: int = int(_env("ANNOTATION_MAX_ATTEMPTS", "3"))
    # Hemat kuota: bila beberapa batch berturut-turut gagal karena server (503/504), anotator itu dihentikan
    # dan dilanjutkan pada run berikutnya.
    annotation_max_consecutive_failures: int = int(_env("ANNOTATION_MAX_CONSECUTIVE_FAILURES", "3"))
    # Jumlah unggahan per permintaan; pedoman cukup dikirim sekali per batch.
    annotation_batch_size: int = int(_env("ANNOTATION_BATCH_SIZE", "10"))
    # Batas total menunggu saat terkena rate limit per menit dalam satu permintaan.
    annotation_max_wait_seconds: int = int(_env("ANNOTATION_MAX_WAIT_SECONDS", "600"))

    api_timeout_seconds: int = int(_env("API_TIMEOUT_SECONDS", "30"))
    api_max_retries: int = int(_env("API_MAX_RETRIES", "4"))
    api_backoff_seconds: float = float(_env("API_BACKOFF_SECONDS", "1"))

    # Batas tweet per kebijakan per hari saat scraping; 0 berarti tanpa batas (hemat kredit TwitterAPI.io).
    collect_max_tweets_per_day: int = int(_env("COLLECT_MAX_TWEETS_PER_DAY", "0"))

    # Percobaan ulang otomatis untuk tahapan yang gagal.
    stage_max_retries: int = int(_env("STAGE_MAX_RETRIES", "1"))

    log_file: Path = Path(_env("PIPELINE_LOG_FILE", "output/pipeline.log"))
    output_dir: Path = Path(_env("OUTPUT_DIR", "output"))


settings = Settings()
