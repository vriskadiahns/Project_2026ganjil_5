"""Pengumpulan data X per rentang waktu, aman terhadap pagination dan kegagalan sementara.

Hemat kredit pencarian X (tagihan dihitung per tweet yang dikembalikan):
1. Rentang waktu yang sudah pernah diambil dicatat di `collection_coverage`, sehingga
   run berikutnya hanya meminta selisihnya.
2. Seluruh keyword satu kebijakan digabung menjadi satu query OR, dan keyword yang
   sudah tercakup keyword lain yang lebih umum tidak ikut dikirim, sehingga tweet
   yang sama tidak dibayar berkali-kali.
3. Batas opsional `COLLECT_MAX_TWEETS_PER_DAY` menghentikan pagination saat kuota
   harian per kebijakan tercapai.
"""
import hashlib
import logging
import re
import time
from datetime import timedelta

import requests

from .settings import settings
from .storage import (
    add_coverage,
    fetch_coverage,
    link_policy_tweets,
    log_event,
    log_ingestion_attempt,
    upsert_tweets,
)

API_URL = "https://api.twitterapi.io/twitter/tweet/advanced_search"
BLIPBIRD_URL = "https://api.blipbird.com/twitter/tweet/advanced_search"
BLIPBIRD_CREDITS_PER_TWEET = 30

# Tarif TwitterAPI.io: 15 kredit per tweet, minimal 15 kredit per request.
CREDITS_PER_TWEET = 15
MIN_CREDITS_PER_REQUEST = 15

LOG = logging.getLogger(__name__)


def _partial(rows, policy, keyword, run_id, cursor, pages_succeeded, reason):
    """Catat kegagalan payload/pagination dan pertahankan halaman yang telah berhasil."""
    LOG.error("collection partial policy=%s keyword=%s cursor=%s; preserving %s rows: %s", policy, keyword, cursor, len(rows), reason)
    log_ingestion_attempt(run_id, policy, keyword, cursor, pages_succeeded + 1, "failed", error=reason)
    if run_id is not None:
        log_event(run_id, "ingestion", "ERROR", "partial API response", {"policy": policy, "keyword": keyword, "failed_cursor": cursor, "pages_succeeded": pages_succeeded, "reason": str(reason)})
    return FetchRows(rows, partial=True, failed_cursor=cursor, pages_succeeded=pages_succeeded)


class FetchRows(list):
    """List kompatibel yang membawa fakta kegagalan halaman tanpa membuang baris sukses."""
    def __init__(self, rows=(), partial=False, failed_cursor=None, pages_succeeded=0, truncated=False):
        super().__init__(rows); self.partial = partial; self.failed_cursor = failed_cursor; self.pages_succeeded = pages_succeeded
        self.truncated = truncated


def _tokens(keyword):
    return re.findall(r"\w+", keyword.lower())


def _contains(tokens, sub):
    return any(tokens[i:i + len(sub)] == sub for i in range(len(tokens) - len(sub) + 1))


def prune_keywords(keywords):
    """Buang keyword yang hasilnya pasti sudah tercakup keyword lain yang lebih umum.

    Tweet yang memuat frasa "program MBG" pasti juga memuat "MBG", sehingga mengirim
    keduanya hanya membuat tweet yang sama dibayar dua kali.
    """
    tokenised = [(keyword, _tokens(keyword)) for keyword in keywords]
    kept = []
    for index, (keyword, tokens) in enumerate(tokenised):
        if not tokens:
            continue
        redundant = False
        for other_index, (_, other) in enumerate(tokenised):
            if other_index == index or not other or not _contains(tokens, other):
                continue
            # frasa lain lebih pendek (lebih umum), atau duplikat yang muncul lebih dulu
            if len(other) < len(tokens) or other_index < index:
                redundant = True
                break
        if not redundant:
            kept.append(keyword)
    return kept


def query_key(terms):
    """Identitas query; coverage lama tidak dipakai bila daftar keyword berubah."""
    canonical = "|".join(sorted(" ".join(_tokens(term)) for term in terms))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]


def build_query(terms, start_at, end_at):
    quoted = [f'"{term}"' for term in terms]
    keyword_part = quoted[0] if len(quoted) == 1 else "(" + " OR ".join(quoted) + ")"
    return f"{keyword_part} lang:in -filter:retweets since_time:{int(start_at.timestamp())} until_time:{int(end_at.timestamp())}"


def match_keyword(text, keywords):
    """Keyword paling spesifik (terpanjang) yang muncul di teks; untuk lineage kolom `keyword`."""
    lowered = (text or "").lower()
    for keyword in sorted(keywords, key=lambda item: -len(_tokens(item))):
        pattern = r"(?<!\w)" + r"\W+".join(re.escape(token) for token in _tokens(keyword)) + r"(?!\w)"
        if re.search(pattern, lowered):
            return keyword
    return keywords[0]


def uncovered_ranges(start_at, end_at, covered):
    """Bagian [start_at, end_at) yang belum pernah diambil."""
    gaps, cursor = [], start_at
    for covered_start, covered_end in sorted(covered):
        if covered_end <= cursor:
            continue
        if covered_start >= end_at:
            break
        if covered_start > cursor:
            gaps.append((cursor, min(covered_start, end_at)))
        cursor = max(cursor, covered_end)
        if cursor >= end_at:
            break
    if cursor < end_at:
        gaps.append((cursor, end_at))
    return gaps


def _daily_chunks(start_at, end_at):
    """Pecah per hari agar kegagalan/batas kuota hanya memengaruhi satu hari."""
    cursor = start_at
    while cursor < end_at:
        chunk_end = min(cursor + timedelta(days=1), end_at)
        yield cursor, chunk_end
        cursor = chunk_end


class IngestionBatch:
    """Hasil tahap ingestion untuk satu kebijakan; belum disimpan ke PostgreSQL."""

    def __init__(self, policy, keywords, query_key):
        self.policy, self.keywords, self.query_key = policy, list(keywords), query_key
        self.chunks = []  # (start, end, rows_by_id, partial, truncated)
        self.partial_details = []
        self.usage = {"api_requests": 0, "tweets_fetched": 0, "estimated_credits": 0, "ranges_fetched": 0,
                      "ranges_skipped": 0, "ranges_truncated": 0}

    @property
    def partial(self):
        return bool(self.partial_details)

    def __len__(self):
        return sum(len(rows) for _, _, rows, _, _ in self.chunks)


def ingest_policy(policy, keywords, start_at, end_at, api_key, fetcher=None, run_id=None, refetch=False, *, blipbird_key=None):
    """Tahap ingestion: ambil dari API hanya rentang [start_at, end_at) yang belum tersimpan.

    Pengambilan dilakukan per hari. `refetch=True` mengabaikan catatan coverage (menghabiskan kredit).
    """
    fetcher = fetcher or _fetch
    is_default_fetcher = fetcher is _fetch
    keywords = list(keywords)
    terms = prune_keywords(keywords)
    batch = IngestionBatch(policy, keywords, query_key(terms))
    label = " OR ".join(terms)
    max_tweets = int(getattr(settings, "collect_max_tweets_per_day", 0) or 0)
    covered = [] if refetch else fetch_coverage(policy, batch.query_key)
    gaps = uncovered_ranges(start_at, end_at, covered)
    gap_seconds = sum((end - start).total_seconds() for start, end in gaps)
    if gap_seconds < (end_at - start_at).total_seconds():
        batch.usage["ranges_skipped"] += 1
    for gap_start, gap_end in gaps:
        for chunk_start, chunk_end in _daily_chunks(gap_start, gap_end):
            if is_default_fetcher:
                fetched = fetcher(policy, label, chunk_start, chunk_end, api_key, run_id=run_id, query_terms=terms,
                                  max_tweets=max_tweets, blipbird_key=blipbird_key)
            else:
                fetched = fetcher(policy, label, chunk_start, chunk_end, api_key)
            by_id = {}
            for row in fetched:
                if not row.get("tweet_id"):
                    continue
                row = dict(row)
                if len(keywords) > 1:
                    row["keyword"] = match_keyword(row.get("text"), keywords)
                by_id[str(row["tweet_id"])] = row
            pages = getattr(fetched, "pages_succeeded", 0)
            partial = bool(getattr(fetched, "partial", False))
            truncated = bool(getattr(fetched, "truncated", False))
            batch.chunks.append((chunk_start, chunk_end, by_id, partial, truncated))
            batch.usage["ranges_fetched"] += 1
            batch.usage["api_requests"] += pages
            batch.usage["tweets_fetched"] += len(fetched)
            # Hitung hasil sebelum deduplikasi. Halaman kosong Blipbird tidak ditagih.
            if blipbird_key and is_default_fetcher:
                batch.usage["estimated_credits"] += len(fetched) * BLIPBIRD_CREDITS_PER_TWEET
            else:
                batch.usage["estimated_credits"] += max(len(fetched) * CREDITS_PER_TWEET, pages * MIN_CREDITS_PER_REQUEST)
            if partial:
                batch.partial_details.append({"policy": policy, "keyword": label, "start_at": chunk_start.isoformat(),
                                              "failed_cursor": fetched.failed_cursor, "pages_succeeded": fetched.pages_succeeded})
            elif truncated:
                batch.usage["ranges_truncated"] += 1
                if run_id is not None:
                    log_event(run_id, "ingestion", "WARNING", "daily tweet budget reached",
                              {"policy": policy, "start_at": chunk_start.isoformat(), "max_tweets": max_tweets, "tweets_fetched": len(fetched)})
    return batch


def store_ingestion(batch, run_id=None):
    """Tahap penyimpanan: simpan unggahan ke PostgreSQL secara idempotent.

    Data dari halaman yang berhasil tetap disimpan walaupun halaman berikutnya gagal;
    rentang yang gagal tidak dicatat sebagai coverage sehingga diambil lagi pada run berikutnya.
    """
    stored = 0
    for chunk_start, chunk_end, by_id, partial, _ in batch.chunks:
        if by_id:
            upsert_tweets(by_id.values())
            stored += len(by_id)
            link_policy_tweets(batch.policy, list(by_id))
        if not partial:
            add_coverage(batch.policy, batch.query_key, chunk_start, chunk_end, run_id, len(by_id))
    return stored


def _fetch(policy, keyword, start_at, end_at, api_key, run_id=None, session=None, sleep=time.sleep, query_terms=None, max_tweets=0, *, blipbird_key=None):
    """Ambil semua halaman; halaman yang telah sukses tetap dikembalikan jika halaman lanjut gagal.

    `query_terms` menggabungkan beberapa keyword dalam satu query OR. `max_tweets` > 0
    menghentikan pagination setelah jumlah itu tercapai (hasil ditandai `truncated`).
    """
    session = session or requests
    url, key = (BLIPBIRD_URL, blipbird_key) if blipbird_key else (API_URL, api_key)
    seen_cursors = set()
    query = build_query(query_terms or [keyword], start_at, end_at)
    rows, pages_succeeded = [], 0
    params = {"query": query, "queryType": "Latest"}
    while True:
        response = None
        for attempt in range(settings.api_max_retries + 1):
            try:
                response = session.get(url, headers={"X-API-Key": key}, params=params.copy(), allow_redirects=False,
                                       timeout=settings.api_timeout_seconds)
                status = response.status_code
                if 300 <= status < 400:
                    raise requests.HTTPError(f"unexpected redirect HTTP {status}", response=response)
                if status in (401, 403):
                    raise requests.HTTPError(f"authentication/authorization HTTP {status}", response=response)
                if status != 429 and not 500 <= status < 600:
                    response.raise_for_status()
                    break
                raise requests.HTTPError(f"transient HTTP {status}", response=response)
            except (requests.Timeout, requests.ConnectionError, requests.HTTPError) as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                retryable = isinstance(exc, (requests.Timeout, requests.ConnectionError)) or status == 429 or (status and 500 <= status < 600)
                if not retryable or attempt >= settings.api_max_retries:
                    log_ingestion_attempt(run_id, policy, keyword, params.get("cursor"), attempt + 1, "failed", status, exc)
                    LOG.error("collection page failed policy=%s keyword=%s cursor=%s status=%s retries=%s; preserving %s prior rows", policy, keyword, params.get("cursor"), status, attempt, len(rows))
                    return _partial(rows, policy, keyword, run_id, params.get("cursor"), pages_succeeded, exc)
                retry_after = getattr(getattr(exc, "response", None), "headers", {}).get("Retry-After")
                try: delay = float(retry_after) if retry_after else settings.api_backoff_seconds * (2 ** attempt)
                except ValueError: delay = settings.api_backoff_seconds * (2 ** attempt)
                LOG.warning("collection retry policy=%s keyword=%s cursor=%s status=%s attempt=%s delay=%s", policy, keyword, params.get("cursor"), status, attempt + 1, delay)
                log_ingestion_attempt(run_id, policy, keyword, params.get("cursor"), attempt + 1, "retry", status, exc)
                sleep(delay)
        if response is None:  # defensive: should be unreachable
            return _partial(rows, policy, keyword, run_id, params.get("cursor"), pages_succeeded, "no response")
        try:
            payload = response.json()
        except ValueError as exc:
            return _partial(rows, policy, keyword, run_id, params.get("cursor"), pages_succeeded, f"invalid JSON: {exc}")
        if not isinstance(payload, dict) or payload.get("status") == "error" or not isinstance(payload.get("tweets"), list):
            return _partial(rows, policy, keyword, run_id, params.get("cursor"), pages_succeeded, "missing or invalid tweets field")
        log_ingestion_attempt(run_id, policy, keyword, params.get("cursor"), attempt + 1, "success", response.status_code)
        for tweet in payload["tweets"]:
            author = tweet.get("author") or {}
            rows.append({"tweet_id": str(tweet.get("id")), "policy": policy, "keyword": keyword, "text": tweet.get("text") or "", "author_username": author.get("userName"), "created_at": tweet.get("createdAt"), "like_count": tweet.get("likeCount", 0), "retweet_count": tweet.get("retweetCount", 0), "reply_count": tweet.get("replyCount", 0)})
        pages_succeeded += 1
        cursor = payload.get("next_cursor")
        has_next = payload.get("has_next_page", bool(cursor))
        if has_next and not cursor:
            return _partial(rows, policy, keyword, run_id, params.get("cursor"), pages_succeeded, "has_next_page without next_cursor")
        if not has_next:
            break
        if max_tweets and len(rows) >= max_tweets:
            LOG.warning("collection budget reached policy=%s keyword=%s rows=%s max=%s", policy, keyword, len(rows), max_tweets)
            return FetchRows(rows, pages_succeeded=pages_succeeded, truncated=True)
        if not isinstance(cursor, str) or cursor in seen_cursors:
            return _partial(rows, policy, keyword, run_id, cursor, pages_succeeded, "invalid or repeated cursor")
        seen_cursors.add(cursor)
        params["cursor"] = cursor
    return FetchRows(rows, pages_succeeded=pages_succeeded)
