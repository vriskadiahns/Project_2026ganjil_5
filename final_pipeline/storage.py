"""Penyimpanan PostgreSQL: unggahan X, kebijakan, anotasi LLM, kesepakatan, dan catatan proses.

Seluruh tabel memakai tweet_id sebagai kunci lineage dan run_id untuk menautkan setiap
hasil ke proses yang menghasilkannya. Penyimpanan bersifat idempotent: data yang sudah
ada tidak disimpan ulang (INSERT ... ON CONFLICT DO NOTHING.
"""
from contextlib import contextmanager
import json
import re
from uuid import uuid4

from .settings import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS tweets (
  tweet_id TEXT PRIMARY KEY, policy TEXT NOT NULL, keyword TEXT NOT NULL, text TEXT NOT NULL CHECK (btrim(text) <> ''),
  author_username TEXT, created_at TIMESTAMPTZ, like_count BIGINT, retweet_count BIGINT, reply_count BIGINT,
  source TEXT NOT NULL DEFAULT 'pipeline', collected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  -- Penanda duplikat teks: unggahan dengan teks sama setelah normalisasi ringan; yang paling awal dipakai.
  is_duplicate BOOLEAN NOT NULL DEFAULT FALSE, duplicate_of TEXT
);
CREATE TABLE IF NOT EXISTS policy_tweets (
  policy TEXT NOT NULL, tweet_id TEXT NOT NULL REFERENCES tweets(tweet_id),
  PRIMARY KEY(policy, tweet_id)
);
CREATE TABLE IF NOT EXISTS collection_coverage (
  policy TEXT NOT NULL, query_key TEXT NOT NULL, start_at TIMESTAMPTZ NOT NULL, end_at TIMESTAMPTZ NOT NULL,
  run_id UUID, tweet_count INTEGER, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(policy, query_key, start_at, end_at)
);
CREATE TABLE IF NOT EXISTS pipeline_runs (
  run_id UUID PRIMARY KEY, command TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running',
  metadata JSONB NOT NULL DEFAULT '{}', started_at TIMESTAMPTZ NOT NULL DEFAULT now(), completed_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS pipeline_stages (
  run_id UUID NOT NULL REFERENCES pipeline_runs(run_id), stage_name TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','running','success','failed','retry','skipped')),
  started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ, input_count INTEGER, output_count INTEGER,
  error_message TEXT, metadata JSONB NOT NULL DEFAULT '{}', attempt INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(run_id, stage_name)
);
CREATE TABLE IF NOT EXISTS pipeline_events (
  event_id BIGSERIAL PRIMARY KEY, run_id UUID REFERENCES pipeline_runs(run_id), stage_name TEXT,
  level TEXT NOT NULL, message TEXT NOT NULL, details JSONB NOT NULL DEFAULT '{}', created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ingestion_attempts (
  attempt_id BIGSERIAL PRIMARY KEY, run_id UUID REFERENCES pipeline_runs(run_id),
  policy TEXT, keyword TEXT, cursor TEXT, attempt_number INTEGER NOT NULL, http_status INTEGER,
  outcome TEXT NOT NULL, error_message TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS data_quality_metrics (
  metric_id BIGSERIAL PRIMARY KEY, run_id UUID NOT NULL REFERENCES pipeline_runs(run_id), stage_name TEXT NOT NULL,
  check_name TEXT NOT NULL, records_checked INTEGER NOT NULL, valid_count INTEGER NOT NULL, invalid_count INTEGER NOT NULL,
  valid_percent DOUBLE PRECISION NOT NULL, status TEXT NOT NULL, details JSONB NOT NULL DEFAULT '{}', checked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Anotasi LLM: model dan versi pedoman disimpan agar hasil model atau pedoman lain tidak tercampur.
CREATE TABLE IF NOT EXISTS annotations (
  annotation_id BIGSERIAL PRIMARY KEY, tweet_id TEXT REFERENCES tweets(tweet_id), annotator TEXT NOT NULL,
  aspect TEXT, sentiment TEXT, status TEXT NOT NULL, raw_response JSONB, annotated_at TIMESTAMPTZ DEFAULT now(),
  run_id UUID, model TEXT, guideline_version TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS annotations_signature_aspect_unique
  ON annotations(tweet_id, annotator, COALESCE(model, ''), COALESCE(guideline_version, ''), COALESCE(aspect, ''));
CREATE TABLE IF NOT EXISTS agreement_metrics (
  metric_id BIGSERIAL PRIMARY KEY, scope TEXT NOT NULL, metric_name TEXT NOT NULL, value DOUBLE PRECISION,
  n_tweets INTEGER NOT NULL, computed_at TIMESTAMPTZ DEFAULT now(),
  run_id UUID REFERENCES pipeline_runs(run_id), annotator_pair TEXT, aspect TEXT, n_units INTEGER
);
"""

_SCHEMA_OVERRIDE = []


def _schema_name():
    schema = (_SCHEMA_OVERRIDE[-1] if _SCHEMA_OVERRIDE else settings.db_schema) or "public"
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", schema):
        raise ValueError("PIPELINE_DB_SCHEMA hanya boleh huruf kecil, angka, dan garis bawah.")
    return schema


@contextmanager
def connect():
    """Satu koneksi = satu transaksi; kegagalan di tengah proses membatalkan seluruh perubahan."""
    if not settings.database_url:
        raise ValueError("DATABASE_URL wajib tersedia di .env untuk pipeline final.")
    try:
        import psycopg
    except ImportError as exc:
        raise ImportError("Instal dependency PostgreSQL: pip install 'psycopg[binary]'.") from exc
    schema = _schema_name()
    options = {} if schema == "public" else {"options": f"-c search_path={schema}"}
    with psycopg.connect(settings.database_url, **options) as connection:
        yield connection


def _rows(cursor):
    columns = [item.name for item in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def initialize_database():
    schema = _schema_name()
    with connect() as connection, connection.cursor() as cursor:
        if schema != "public":
            cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            cursor.execute(f"SET search_path TO {schema}")
        cursor.execute(SCHEMA)


# Catatan proses pipeline ------------------------------------------

def begin_pipeline_run(command, metadata=None):
    run_id = uuid4()
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO pipeline_runs(run_id, command, metadata) VALUES (%s,%s,%s::jsonb)",
            (run_id, command, json.dumps(metadata or {}, default=str)),
        )
    return run_id


def complete_pipeline_run(run_id):
    set_pipeline_run_status(run_id, "completed")


def set_pipeline_run_status(run_id, status, error=None, metadata=None):
    """Status: running, completed, partial, atau failed."""
    extra = dict(metadata or {})
    if error:
        extra["error"] = str(error)
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            """UPDATE pipeline_runs SET status=%s,
               completed_at=CASE WHEN %s IN ('completed','failed','partial') THEN now() ELSE completed_at END,
               metadata=metadata || %s::jsonb WHERE run_id=%s""",
            (status, status, json.dumps(extra, default=str), run_id),
        )


def fail_pipeline_run(run_id, error):
    set_pipeline_run_status(run_id, "failed", error)


def stage_status(run_id, stage_name):
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT status, attempt FROM pipeline_stages WHERE run_id=%s AND stage_name=%s", (run_id, stage_name))
        row = cursor.fetchone()
        return (row[0], row[1]) if row else (None, 0)


def begin_stage(run_id, stage_name, input_count=None, status="running", attempt=1):
    """Status `retry` dipakai saat tahapan yang sebelumnya gagal dijalankan kembali."""
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO pipeline_stages(run_id,stage_name,status,started_at,input_count,attempt)
               VALUES (%s,%s,%s,clock_timestamp(),%s,%s)
               ON CONFLICT(run_id,stage_name) DO UPDATE SET status=EXCLUDED.status, started_at=EXCLUDED.started_at,
               finished_at=NULL, input_count=EXCLUDED.input_count, output_count=NULL, error_message=NULL,
               attempt=EXCLUDED.attempt""",
            (run_id, stage_name, status, input_count, attempt),
        )


def finish_stage(run_id, stage_name, status="success", output_count=None, error=None, metadata=None, input_count=None):
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO pipeline_stages(run_id,stage_name,status,started_at,finished_at,input_count,output_count,error_message,metadata)
               VALUES (%s,%s,%s,clock_timestamp(),clock_timestamp(),%s,%s,%s,%s::jsonb)
               ON CONFLICT(run_id,stage_name) DO UPDATE SET status=EXCLUDED.status, finished_at=clock_timestamp(),
               input_count=COALESCE(EXCLUDED.input_count, pipeline_stages.input_count),
               output_count=EXCLUDED.output_count, error_message=EXCLUDED.error_message,
               metadata=pipeline_stages.metadata || EXCLUDED.metadata""",
            (run_id, stage_name, status, input_count, output_count, str(error) if error else None,
             json.dumps(metadata or {}, default=str)),
        )


def log_event(run_id, stage_name, level, message, details=None):
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO pipeline_events(run_id,stage_name,level,message,details) VALUES (%s,%s,%s,%s,%s::jsonb)",
            (run_id, stage_name, level, message, json.dumps(details or {}, default=str)),
        )


def log_ingestion_attempt(run_id, policy, keyword, cursor, attempt_number, outcome, http_status=None, error=None):
    """Catat setiap percobaan request ke API tanpa menyimpan API key."""
    with connect() as connection, connection.cursor() as cursor_db:
        cursor_db.execute(
            """INSERT INTO ingestion_attempts(run_id,policy,keyword,cursor,attempt_number,http_status,outcome,error_message)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (run_id, policy, keyword, cursor, attempt_number, http_status, outcome, str(error) if error else None),
        )


def write_quality_metrics(run_id, stage_name, metrics):
    with connect() as connection, connection.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO data_quality_metrics(run_id,stage_name,check_name,records_checked,valid_count,invalid_count,valid_percent,status,details)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
            [(run_id, stage_name, m["check_name"], m["records_checked"], m["valid_count"], m["invalid_count"],
              m["valid_percent"], m["status"], json.dumps(m.get("details") or {}, default=str)) for m in metrics],
        )


# Pengumpulan data ---------------------------------------------------------------

def upsert_tweets(rows, source="pipeline"):
    """Simpan unggahan; tweet_id yang sudah tersimpan tidak dibuat ulang."""
    rows = list(rows)
    if not rows:
        return 0
    sql = """INSERT INTO tweets (tweet_id, policy, keyword, text, author_username, created_at, like_count, retweet_count, reply_count, source)
             VALUES (%(tweet_id)s,%(policy)s,%(keyword)s,%(text)s,%(author_username)s,%(created_at)s,%(like_count)s,%(retweet_count)s,%(reply_count)s,%(source)s)
             ON CONFLICT(tweet_id) DO NOTHING"""
    if source == "pipeline":
        # Unggahan yang sudah tersimpan dari sumber lain tetap satu baris dan ditandai sebagai hasil pengumpulan.
        sql = sql.replace("DO NOTHING", "DO UPDATE SET source='pipeline', created_at=COALESCE(tweets.created_at, EXCLUDED.created_at) "
                                        "WHERE tweets.source <> 'pipeline'")
    defaults = {"author_username": None, "created_at": None, "like_count": 0, "retweet_count": 0, "reply_count": 0}
    records = [{**defaults, **row, "source": source} for row in rows]
    with connect() as connection, connection.cursor() as cursor:
        cursor.executemany(sql, records)
        return len(records)


def mark_duplicates():
    """Tandai duplikat teks pada data hasil pengumpulan (idempotent, tidak menghapus apa pun).

    Teks dinormalisasi ringan (huruf kecil, tanpa URL dan mention, spasi dirapikan). Dalam setiap
    kelompok teks yang sama, unggahan paling awal dipakai dan sisanya ditandai is_duplicate
    dengan duplicate_of berisi tweet_id yang dipakai. Kebijakan dari unggahan duplikat ikut
    dihubungkan ke unggahan yang dipakai agar tetap terhitung pada kebijakan tersebut.
    """
    from .duplicates import light_normalize
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT tweet_id, text, created_at FROM tweets WHERE source='pipeline'")
        rows = cursor.fetchall()
        groups = {}
        for tweet_id, text, created_at in rows:
            key = light_normalize(text)
            if key:
                groups.setdefault(key, []).append((created_at is None, created_at, tweet_id))
        mapping = []
        for members in groups.values():
            if len(members) < 2:
                continue
            members.sort(key=lambda item: (item[0], item[1] or 0, item[2]))
            keep = members[0][2]
            mapping.extend((tweet_id, keep) for _, _, tweet_id in members[1:])
        cursor.execute("CREATE TEMP TABLE _dup(tweet_id TEXT PRIMARY KEY, keep_id TEXT) ON COMMIT DROP")
        cursor.executemany("INSERT INTO _dup VALUES (%s,%s)", mapping)
        cursor.execute("""UPDATE tweets t SET is_duplicate=FALSE, duplicate_of=NULL
                          WHERE t.source='pipeline' AND t.is_duplicate AND NOT EXISTS (SELECT 1 FROM _dup d WHERE d.tweet_id=t.tweet_id)""")
        restored = cursor.rowcount
        cursor.execute("""UPDATE tweets t SET is_duplicate=TRUE, duplicate_of=d.keep_id
                          FROM _dup d WHERE d.tweet_id=t.tweet_id AND (NOT t.is_duplicate OR t.duplicate_of IS DISTINCT FROM d.keep_id)""")
        marked = cursor.rowcount
        cursor.execute("""INSERT INTO policy_tweets(policy, tweet_id)
                          SELECT DISTINCT p.policy, d.keep_id FROM _dup d JOIN policy_tweets p ON p.tweet_id=d.tweet_id
                          ON CONFLICT DO NOTHING""")
        linked = cursor.rowcount
        cursor.execute("SELECT count(*) FILTER (WHERE is_duplicate), count(*) FROM tweets WHERE source='pipeline'")
        duplicates, total = cursor.fetchone()
    return {"tweet_hasil_pengumpulan": total, "ditandai_duplikat": duplicates, "dipakai": total - duplicates,
            "baru_ditandai": marked, "batal_ditandai": restored, "kebijakan_dipindahkan_ke_tweet_asli": linked}


def fetch_coverage(policy, query_key):
    """Rentang waktu yang sudah berhasil diambil dari API untuk kebijakan dan query ini."""
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT start_at, end_at FROM collection_coverage WHERE policy=%s AND query_key=%s ORDER BY start_at", (policy, query_key))
        return [(row[0], row[1]) for row in cursor.fetchall()]


def add_coverage(policy, query_key, start_at, end_at, run_id=None, tweet_count=None):
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO collection_coverage(policy,query_key,start_at,end_at,run_id,tweet_count) VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT(policy,query_key,start_at,end_at) DO NOTHING""",
            (policy, query_key, start_at, end_at, run_id, tweet_count),
        )


def link_policy_tweets(policy, tweet_ids):
    """Satu tweet dapat relevan untuk lebih dari satu kebijakan."""
    with connect() as connection, connection.cursor() as cursor:
        cursor.executemany("INSERT INTO policy_tweets VALUES (%s,%s) ON CONFLICT DO NOTHING", [(policy, tweet_id) for tweet_id in tweet_ids])


# Pelabelan LLM dan label akhir ------------------------------------

def fetch_tweet_ids_in_range(start_at=None, end_at=None, policies=None):
    """Unggahan hasil pengumpulan yang bukan duplikat; tanpa rentang berarti seluruh data."""
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            """SELECT DISTINCT t.tweet_id FROM tweets t JOIN policy_tweets p USING(tweet_id)
               WHERE NOT t.is_duplicate AND (%s::timestamptz IS NULL OR t.created_at >= %s)
               AND (%s::timestamptz IS NULL OR t.created_at < %s) AND (%s::text[] IS NULL OR p.policy = ANY(%s::text[]))
               ORDER BY t.tweet_id""",
            (start_at, start_at, end_at, end_at, policies, policies),
        )
        return [row[0] for row in cursor.fetchall()]


def fetch_tweets_for_annotation(tweet_ids=None):
    with connect() as connection, connection.cursor() as cursor:
        if tweet_ids is None:
            cursor.execute("SELECT tweet_id, text, policy, keyword, created_at FROM tweets WHERE NOT is_duplicate ORDER BY tweet_id")
        else:
            cursor.execute("SELECT tweet_id, text, policy, keyword, created_at FROM tweets WHERE tweet_id = ANY(%s) ORDER BY tweet_id", (list(tweet_ids),))
        return _rows(cursor)


def _signature(annotator, model, guideline_version):
    if model is None and guideline_version is None:
        from .annotation import annotator_signature
        try:
            return annotator_signature(annotator)
        except KeyError:
            return None, None
    return model, guideline_version


def save_annotation(tweet_id, annotator, pairs, raw_response, status="success", run_id=None, model=None, guideline_version=None):
    """Satu baris per aspek. Hasil sukses yang sudah ada tidak ditimpa; hasil gagal boleh diganti.

    Hasil ditandai dengan model dan versi pedoman; bawaannya model dan pedoman yang sedang dipakai.
    """
    model, guideline_version = _signature(annotator, model, guideline_version)
    payload = raw_response
    if isinstance(raw_response, str):
        try:
            payload = json.loads(raw_response)
        except json.JSONDecodeError:
            payload = raw_response
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            """DELETE FROM annotations WHERE tweet_id=%s AND annotator=%s AND status <> 'success'
               AND model IS NOT DISTINCT FROM %s AND guideline_version IS NOT DISTINCT FROM %s""",
            (tweet_id, annotator, model, guideline_version))
        rows = [(tweet_id, annotator, aspect, sentiment, status, json.dumps(payload), run_id, model, guideline_version)
                for aspect, sentiment in pairs] if pairs \
            else [(tweet_id, annotator, None, None, status, json.dumps(payload), run_id, model, guideline_version)]
        cursor.executemany(
            """INSERT INTO annotations(tweet_id,annotator,aspect,sentiment,status,raw_response,run_id,model,guideline_version)
               VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s) ON CONFLICT DO NOTHING""",
            rows,
        )


def fetch_annotation_map(annotator, tweet_ids=None, model=None, guideline_version=None):
    """{tweet_id: [(aspect, sentiment), ...]} untuk hasil anotasi valid dari model dan pedoman yang sedang dipakai."""
    model, guideline_version = _signature(annotator, model, guideline_version)
    sql = """SELECT tweet_id,aspect,sentiment FROM annotations WHERE annotator=%s AND status='success' AND aspect IS NOT NULL
             AND model IS NOT DISTINCT FROM %s AND guideline_version IS NOT DISTINCT FROM %s"""
    params = [annotator, model, guideline_version]
    if tweet_ids is not None:
        sql += " AND tweet_id = ANY(%s)"
        params.append(list(tweet_ids))
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(sql, params)
        result = {}
        for tweet_id, aspect, sentiment in cursor.fetchall():
            result.setdefault(str(tweet_id), []).append((aspect, sentiment))
        return result


def write_metrics(metrics, run_id=None):
    with connect() as connection, connection.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO agreement_metrics(scope,metric_name,value,n_tweets,run_id,annotator_pair,aspect,n_units)
               VALUES (%(scope)s,%(metric_name)s,%(value)s,%(n_tweets)s,%(run_id)s,%(annotator_pair)s,%(aspect)s,%(n_units)s)""",
            [{"annotator_pair": None, "aspect": None, "n_units": None, **metric, "run_id": run_id} for metric in metrics],
        )


# Penerapan pipeline: pra-pemrosesan, klasifikasi, analisis temporal -----------------------


def query(sql, params=()):
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(sql, params)
        return _rows(cursor)
