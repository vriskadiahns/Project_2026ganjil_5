"""
Social Network Analysis (SNA) jaringan reply/mention pada data X, digabung dengan label
aspek-sentimen, untuk divisualisasikan di Gephi.

Data yang dipakai sama dengan data yang dibagikan ke anotator manusia (export-day tanpa
--date): seluruh tweet di tabel `tweets` PostgreSQL yang bukan duplikat.

Jalankan dari folder project (venv aktif):
    python sna.py --csv data/sebelum_anotasi/data_mentah.csv --labels output/label_akhir/label_akhir_5anotator.csv
    python sna.py --labels output/label_akhir/label_akhir_5anotator.csv     (baca dari PostgreSQL)

Hasil di output/sna/:
    data_sna.csv            tweet yang dipakai (+ label bila ada)
    edges_raw.csv           satu baris per interaksi reply/mention (+ label tweetnya)
    edges_weighted.csv      bobot = jumlah interaksi A -> B
    centrality.csv          degree, betweenness, PageRank, komunitas, sentimen dominan akun
    komunitas.csv           ringkasan 10 komunitas terbesar: kebijakan, aspek, sentimen, akun utama
    statistik_graf.csv      node, edge, density, reciprocity, modularity, dst.
    graph.gexf              buka di Gephi (atribut node: community, pagerank, sentimen_dominan, ...)
"""

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

import networkx as nx
import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "output" / "sna"

COLUMN_MAP = {
    "id": "tweet_id", "username": "author_username", "author": "author_username",
    "full_text": "text", "content": "text", "createdAt": "created_at",
    "likeCount": "like_count", "retweetCount": "retweet_count", "replyCount": "reply_count",
}
REQUIRED = ["keyword", "tweet_id", "text", "author_username", "created_at",
            "like_count", "retweet_count", "reply_count"]
EDWARD = ["Komunikasi", "Sumber Daya", "Disposisi", "Struktur Birokrasi"]
UNIDENTIFIED = "Tidak Teridentifikasi"


# ---------------------------------------------------------------------------
# 1. Data
# ---------------------------------------------------------------------------
def load_from_database():
    """Tweet yang sama dengan export-day tanpa --date: sumber pipeline, bukan duplikat."""
    from final_pipeline.storage import connect
    sql = """SELECT t.tweet_id, string_agg(DISTINCT p.policy, ' | ') AS policy, t.keyword, t.text,
                    t.author_username, t.created_at, t.like_count, t.retweet_count, t.reply_count
             FROM tweets t JOIN policy_tweets p USING(tweet_id)
             WHERE t.source='pipeline' AND NOT t.is_duplicate
             GROUP BY t.tweet_id, t.keyword, t.text, t.author_username, t.created_at,
                      t.like_count, t.retweet_count, t.reply_count"""
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(sql)
        columns = [c.name for c in cursor.description]
        frame = pd.DataFrame(cursor.fetchall(), columns=columns)
    print(f"PostgreSQL: {len(frame):,} tweet")
    return frame


def load_from_csv(paths):
    frames = []
    for p in paths:
        part = pd.read_csv(p, dtype=str, encoding_errors="replace").rename(columns=COLUMN_MAP)
        missing = [c for c in REQUIRED if c not in part.columns]
        if missing:
            sys.exit(f"File {p} tidak punya kolom {missing}. Tambahkan pemetaannya di COLUMN_MAP.")
        part = part[REQUIRED + (["policy"] if "policy" in part.columns else [])]
        # ID yang bukan angka utuh (misalnya 2.09E+18 dari Excel) dianggap rusak
        part.loc[~part["tweet_id"].fillna("").str.strip().str.fullmatch(r"\d+"), "tweet_id"] = pd.NA
        print(f"{Path(p).name}: {len(part):,} baris")
        frames.append(part)
    frame = pd.concat(frames, ignore_index=True)
    created = pd.to_datetime(frame["created_at"], utc=True, errors="coerce")
    key = frame["author_username"].str.lower().str.strip() + "|" + created.astype(str) + "|" + frame["text"].astype(str).str.strip()
    frame = frame[~key.duplicated(keep="last")]
    return frame[frame["tweet_id"].isna() | ~frame["tweet_id"].duplicated(keep="last")]


def load_labels(path):
    """Label konsensus manusia (tweet_id, aspect, sentiment) atau label_akhir_llm.csv."""
    labels = pd.read_csv(path, dtype={"tweet_id": str})
    if "aspect_final" in labels.columns:  # label_akhir_llm.csv
        labels = labels.rename(columns={"aspect_final": "aspect", "label_final": "sentiment"})
    labels = labels[["tweet_id", "aspect", "sentiment"]].copy()
    labels["pair"] = [a if pd.isna(s) else f"{a}-{s}" for a, s in zip(labels["aspect"], labels["sentiment"])]
    grouped = labels.groupby("tweet_id")
    per_tweet = pd.DataFrame({
        "aspek": grouped["aspect"].agg(lambda v: " | ".join(sorted(set(v.dropna())))),
        "label": grouped["pair"].agg(" | ".join),
        "sentimen_tweet": grouped["sentiment"].agg(lambda v: _tweet_sentiment(v.dropna().tolist())),
    })
    print(f"Label: {len(per_tweet):,} tweet dari {Path(path).name}")
    return per_tweet


def _tweet_sentiment(values):
    """Satu sentimen per tweet: tunggal bila semua aspek sama, 'campuran' bila berbeda."""
    values = set(values)
    if not values:
        return "tidak teridentifikasi"
    return values.pop() if len(values) == 1 else "campuran"


def _top3(series):
    """Tiga nilai tersering; bila jumlahnya sama, diurutkan menurut nama agar hasil tetap."""
    counts = sorted(series.dropna().value_counts().items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    return ", ".join(f"{k} ({v})" for k, v in counts)


def _dominant(values):
    values = [v for v in values if isinstance(v, str) and v]
    if not values:
        return ""
    (top, count), *rest = Counter(values).most_common()
    return "seimbang" if rest and rest[0][1] == count else top


# ---------------------------------------------------------------------------
# 2-6. Edge, graf, centrality, komunitas, simpan
# ---------------------------------------------------------------------------
LEADING = re.compile(r"^\s*((?:@\w{1,15}\s*)+)")
HANDLE = re.compile(r"@(\w{1,15})")


def extract_edges(df):
    """@username di awal teks = reply; @username di tengah teks = mention. Self-loop dibuang."""
    rows = []
    for r in df.itertuples(index=False):
        text, src = r.text, r.author_username
        m = LEADING.match(text)
        lead = HANDLE.findall(m.group(1)) if m else []
        rest = text[m.end():] if m else text
        for tgt, etype in [(h, "reply") for h in lead] + [(h, "mention") for h in HANDLE.findall(rest)]:
            tgt = tgt.lower()
            if tgt != src:
                rows.append({"source": src, "target": tgt, "type": etype, "tweet_id": r.tweet_id,
                             "policy": getattr(r, "policy", r.keyword), "aspek": getattr(r, "aspek", ""),
                             "sentimen_tweet": getattr(r, "sentimen_tweet", "")})
    return pd.DataFrame(rows)


def _louvain(graph, seed=42):
    """Louvain yang hasilnya selalu sama setiap kali dijalankan.

    Urutan iterasi set berisi string berubah tiap proses Python (hash randomization), sehingga
    seed saja tidak cukup. Node diganti dulu dengan bilangan bulat menurut urutan nama akun,
    lalu hasil komunitas dipetakan kembali ke nama akun.
    """
    names = sorted(graph.nodes)
    index = {name: i for i, name in enumerate(names)}
    H = nx.Graph()
    H.add_nodes_from(range(len(names)))
    H.add_weighted_edges_from(sorted((min(index[a], index[b]), max(index[a], index[b]), d["weight"])
                                     for a, b, d in graph.edges(data=True)))
    parts = nx.community.louvain_communities(H, weight="weight", seed=seed)
    communities = [{names[i] for i in part} for part in parts]
    return sorted(communities, key=lambda c: (-len(c), min(c)))


PARTISI = ROOT / "data" / "partisi_komunitas_louvain.csv"


def _komunitas(giant):
    """Komunitas giant component.

    Louvain bersifat heuristik: urutan pemrosesan node memengaruhi hasil, sehingga dua kali
    menjalankan Louvain bisa menghasilkan partisi sedikit berbeda. Partisi dari run yang dipakai
    di laporan disimpan di data/partisi_komunitas_louvain.csv dan dipakai ulang agar seluruh
    nilai (modularity, ringkasan komunitas, atribut Gephi) selalu sama dengan laporan.
    Bila berkas itu tidak ada, Louvain dijalankan (deterministik) dan partisinya disimpan.
    """
    if PARTISI.exists():
        stored = pd.read_csv(PARTISI, dtype={"username": str})
        groups = stored.groupby("community")["username"].apply(set)
        communities = [groups[i] for i in sorted(groups.index)]
        missing = set(giant.nodes) - set().union(*communities)
        if missing:
            sys.exit(f"{len(missing)} akun giant component tidak ada di {PARTISI.name}; hapus berkas itu untuk menjalankan Louvain ulang.")
        print(f"Komunitas: partisi tersimpan ({PARTISI.name}), {len(communities)} komunitas")
        return communities
    communities = _louvain(giant)
    pd.DataFrame([(u, i) for i, c in enumerate(communities) for u in sorted(c)], columns=["username", "community"]) \
        .to_csv(PARTISI, index=False, encoding="utf-8-sig")
    print(f"Komunitas: Louvain dijalankan, partisi disimpan ke {PARTISI.name}")
    return communities


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--csv", nargs="+", help="Baca dari CSV, bukan dari PostgreSQL.")
    parser.add_argument("--labels", help="label_konsensus_manusia.csv atau label_akhir_llm.csv.")
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True)

    df = load_from_csv(args.csv) if args.csv else load_from_database()
    for c in ["like_count", "retweet_count", "reply_count"]:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype(int)
    df["author_username"] = df["author_username"].astype(str).str.lower().str.strip()
    df["text"] = df["text"].astype(str)
    df["tweet_id"] = df["tweet_id"].astype("string")
    if "policy" not in df.columns:
        df["policy"] = df["keyword"]
    if args.labels:
        df = df.merge(load_labels(args.labels), left_on="tweet_id", right_index=True, how="left")
        print(f"Tweet berlabel: {df['label'].notna().sum():,} dari {len(df):,}")
    df.to_csv(OUT / "data_sna.csv", index=False, encoding="utf-8-sig")
    print(f"Total tweet: {len(df):,} | akun unik: {df['author_username'].nunique():,}")

    edges = extract_edges(df)
    has_at = df["text"].str.contains(r"@\w", regex=True).mean()
    starts_at = df["text"].str.match(r"^\s*@\w").mean()
    print(f"Tweet mengandung @     : {has_at:.1%}")
    print(f"Tweet diawali @ (reply): {starts_at:.1%}")
    if edges.empty:
        sys.exit("Tidak ada edge yang terbentuk.")
    print(edges["type"].value_counts().to_string(), "\n")
    edges.to_csv(OUT / "edges_raw.csv", index=False, encoding="utf-8-sig")

    w = edges.groupby(["source", "target"]).size().reset_index(name="weight")
    G = nx.from_pandas_edgelist(w, "source", "target", "weight", create_using=nx.DiGraph)
    authors = set(df["author_username"])

    # Graf tidak berarah untuk Louvain: bobot = jumlah interaksi dua arah (A->B + B->A), Bab 3.8.
    # G.to_undirected() tidak menjumlahkan bobot, jadi dibangun manual.
    U = nx.Graph()
    U.add_nodes_from(G.nodes)
    for a, b, data in G.edges(data=True):
        if U.has_edge(a, b):
            U[a][b]["weight"] += data["weight"]
        else:
            U.add_edge(a, b, weight=data["weight"])
    comps = sorted(nx.connected_components(U), key=len, reverse=True)
    giant = U.subgraph(comps[0]).copy()

    n = G.number_of_nodes()
    k = min(n, 1000) if n > 3000 else None  # sampling agar betweenness tidak lama
    cent = pd.DataFrame({
        "in_degree": dict(G.in_degree(weight="weight")),
        "out_degree": dict(G.out_degree(weight="weight")),
        "betweenness": nx.betweenness_centrality(G, k=k, weight=None, seed=42),
        "pagerank": nx.pagerank(G, weight="weight"),
    }).rename_axis("username")
    cent["is_author"] = cent.index.map(lambda u: u in authors)

    communities = _komunitas(giant)
    Q = nx.community.modularity(giant, communities, weight="weight")
    comm_map = {u: i for i, c in enumerate(communities) for u in c}
    cent["community"] = cent.index.map(lambda u: comm_map.get(u, -1))

    # Atribut akun dari tweet yang ditulisnya: kebijakan, aspek, dan sentimen dominan
    by_author = df.groupby("author_username")
    cent["jumlah_tweet"] = cent.index.map(by_author.size()).fillna(0).astype(int)
    cent["kebijakan_dominan"] = cent.index.map(by_author["policy"].agg(_dominant)).fillna("")
    if args.labels:
        aspects = df.assign(a=df["aspek"].str.split(" | ", regex=False)).explode("a")
        cent["aspek_dominan"] = cent.index.map(aspects.groupby("author_username")["a"].agg(_dominant)).fillna("")
        # Sentimen tweet yang ditujukan ke akun (Tabel 3.3), dari edge reply/mention
        received = edges.groupby("target")["sentimen_tweet"].agg(_dominant)
        cent["sentimen_diterima"] = cent.index.map(received).fillna("")
        own = cent.index.map(by_author["sentimen_tweet"].agg(_dominant)).fillna("")
        # Penulis: dari tweet yang ditulis; akun yang hanya disebut: dari tweet yang menyebutnya (Bab 1.3 poin 8)
        cent["sentimen_dominan"] = [o if a else r for o, a, r in
                                    zip(own, cent["is_author"], cent["sentimen_diterima"])]
        cent["sumber_sentimen"] = ["tweet sendiri" if a else "tweet yang menyebut" for a in cent["is_author"]]
    for column in cent.columns:
        values = cent[column]
        nx.set_node_attributes(G, {u: (v.item() if hasattr(v, "item") else v) for u, v in values.items()}, column)

    # Ringkasan 10 komunitas terbesar
    summary = []
    for i, members in enumerate(communities[:10]):
        tweets = df[df["author_username"].isin(members)]
        row = {"community": i, "jumlah_akun": len(members), "jumlah_tweet": len(tweets),
               "akun_pagerank_tertinggi": ", ".join(cent.loc[sorted(members)].nlargest(5, "pagerank").index),
               "kebijakan_teratas": _top3(tweets["policy"])}
        if args.labels and len(tweets):
            labelled = tweets.dropna(subset=["label"])
            row["tweet_berlabel"] = len(labelled)
            for s in ["negatif", "positif", "netral", "campuran", "tidak teridentifikasi"]:
                row[f"%_{s}"] = round(100 * (labelled["sentimen_tweet"] == s).mean(), 1) if len(labelled) else None
            exploded = labelled["aspek"].str.split(" | ", regex=False).explode()
            row["aspek_teratas"] = _top3(exploded)
        summary.append(row)
    pd.DataFrame(summary).to_csv(OUT / "komunitas.csv", index=False, encoding="utf-8-sig")

    stats = {
        "node": G.number_of_nodes(), "edge": G.number_of_edges(), "density": nx.density(G),
        "reciprocity": nx.reciprocity(G), "komponen_terhubung": len(comps),
        "giant_component_node": giant.number_of_nodes(),
        "giant_component_persen": 100 * giant.number_of_nodes() / G.number_of_nodes(),
        "node_penulis": int(cent["is_author"].sum()), "jumlah_komunitas": len(communities), "modularity_Q": Q,
    }
    pd.Series(stats, name="nilai").rename_axis("statistik").to_csv(OUT / "statistik_graf.csv", encoding="utf-8-sig")
    print("=== Statistik graf ===")
    for key, value in stats.items():
        print(f"{key:24}: {value:,.4f}" if isinstance(value, float) else f"{key:24}: {value:,}")
    for col in ["in_degree", "betweenness", "pagerank"]:
        print(f"\n--- Top 10 {col} ---")
        print(cent[col].sort_values(ascending=False).head(10).to_string())

    cent.sort_values("pagerank", ascending=False).to_csv(OUT / "centrality.csv", encoding="utf-8-sig")
    w.to_csv(OUT / "edges_weighted.csv", index=False, encoding="utf-8-sig")
    nx.write_gexf(G, OUT / "graph.gexf")
    print(f"\nHasil disimpan di {OUT} (graph.gexf untuk Gephi)")


if __name__ == "__main__":
    main()
