"""Ekspor label aspek-sentimen tiga anotator LLM dari PostgreSQL ke data/sesudah_anotasi/label_llm_per_anotator.csv.

Jalankan dari folder project (database menyala, .env tersedia):
    python ekspor_label_llm.py
"""
import os, sys, pathlib
ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GROQ_MODEL", "gemini-3.5-flash")  
import pandas as pd
from final_pipeline.storage import fetch_annotation_map, fetch_tweet_ids_in_range, fetch_tweets_for_annotation

MODEL = {"groq": "gemini-3.5-flash", "gemini": "gemma-4-31b-it", "qwen": "qwen3.8-27b"}
ids = fetch_tweet_ids_in_range(None, None, None)
tweets = pd.DataFrame(fetch_tweets_for_annotation(ids))[["tweet_id", "text", "policy"]]
rows = []
for slot, model in MODEL.items():
    for tid, pairs in fetch_annotation_map(slot, ids).items():
        for aspect, sentiment in pairs:
            rows.append({"tweet_id": tid, "annotator": model, "aspect": aspect, "sentiment": sentiment})
out = pd.DataFrame(rows).merge(tweets, on="tweet_id", how="left")
out.to_csv(ROOT / "data" / "sesudah_anotasi" / "label_llm_per_anotator.csv", index=False, encoding="utf-8-sig")
print("Tersimpan:", len(out), "baris,", out["tweet_id"].nunique(), "unggahan")
