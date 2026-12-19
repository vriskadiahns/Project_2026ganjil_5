"""Antarmuka baris perintah final project Analisis Media Sosial (data X tentang kebijakan pemerintah).

  python -m final_pipeline.cli init-db                                   # buat tabel PostgreSQL
  python -m final_pipeline.cli collect-day --date 2026-11-14             # scraping satu hari (WIB) ke PostgreSQL
  python -m final_pipeline.cli export-day --annotator aqila --annotator berli   # lembar pelabelan manusia
  python -m final_pipeline.cli check-manual-labels data/<lembar>.xlsx    # periksa lembar yang sudah diisi
  python -m final_pipeline.cli annotate-day                              # anotasi tiga LLM + Fleiss' Kappa
  python -m final_pipeline.cli annotate-sample --jumlah 3                # contoh anotasi beberapa unggahan, hasil di terminal
"""
import argparse
from datetime import timedelta
import json
import logging
from pathlib import Path

from .policies import POLICY_KEYWORDS
from .settings import settings
from .storage import (
    begin_pipeline_run, complete_pipeline_run, fail_pipeline_run, initialize_database, set_pipeline_run_status,
)


def _print(payload):
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _parser():
    parser = argparse.ArgumentParser(description="Final project Analisis Media Sosial: data X kebijakan pemerintah")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db", help="Buat atau perbarui struktur tabel PostgreSQL.")

    day = sub.add_parser("collect-day", help="Ambil data satu hari (WIB) dari X dan simpan ke PostgreSQL.")
    day.add_argument("--date", help="Tanggal WIB YYYY-MM-DD; default kemarin.")
    day.add_argument("--policy", action="append", choices=POLICY_KEYWORDS, help="Kebijakan yang diambil; ulangi untuk beberapa kebijakan.")
    day.add_argument("--exclude-policy", action="append", choices=POLICY_KEYWORDS, help="Kebijakan yang tidak diambil.")
    day.add_argument("--refetch", action="store_true", help="Ambil ulang hari tersebut dari API (menghabiskan kredit).")

    export_day = sub.add_parser("export-day", help="Ekspor data dari PostgreSQL ke Excel untuk pelabelan manusia (tanpa API).")
    export_day.add_argument("--date", help="Tanggal WIB YYYY-MM-DD; tanpa --date berarti seluruh data (duplikat tidak ikut).")
    export_day.add_argument("--policy", action="append", choices=POLICY_KEYWORDS)
    export_day.add_argument("--exclude-policy", action="append", choices=POLICY_KEYWORDS)
    export_day.add_argument("--output", help="Berkas Excel; default output/pelabelan_manual_<tanggal>.xlsx")
    export_day.add_argument("--annotator", action="append", help="Nama anotator manusia; satu berkas Excel per anotator.")

    check_day = sub.add_parser("check-manual-labels", help="Periksa lembar pelabelan manusia yang sudah diisi.")
    check_day.add_argument("path")

    llm_day = sub.add_parser("annotate-day", help="Anotasi tiga LLM, Fleiss' Kappa, dan label akhir LLM.")
    llm_day.add_argument("--date", help="Tanggal WIB YYYY-MM-DD; tanpa --date berarti seluruh data (duplikat tidak ikut).")
    llm_day.add_argument("--policy", action="append", choices=POLICY_KEYWORDS)
    llm_day.add_argument("--run-id", help="UUID run yang akan dilanjutkan.")
    llm_day.add_argument("--output-dir", default=None)
    llm_day.add_argument("--ids-file", help="CSV berkolom tweet_id; hanya unggahan ini yang dianotasi.")

    sample = sub.add_parser("annotate-sample", help="Anotasi beberapa unggahan dengan tiga LLM; hasil hanya ditampilkan di terminal.")
    sample.add_argument("--jumlah", type=int, default=3, help="Jumlah unggahan; default 3.")
    sample.add_argument("--seed", type=int, default=1, help="Seed pemilihan unggahan acak.")
    sample.add_argument("--csv", default="data/sebelum_anotasi/data_mentah.csv", help="Data hasil scraping.")
    return parser


def _annotate_sample(path, jumlah, seed):
    """Ambil beberapa unggahan acak (satu per kebijakan) lalu tampilkan label ketiga LLM dan suara mayoritasnya."""
    from collections import Counter
    import pandas as pd
    from .annotation import annotate_batch, annotator_model, pair_label, validate_annotation
    from .settings import ANNOTATORS, UNIDENTIFIED

    data = pd.read_csv(path, dtype={"tweet_id": str})
    data = data[data["text"].str.len().between(100, 300)]
    tweets = data.groupby("policy").sample(1, random_state=seed)
    tweets = tweets.sample(min(jumlah, len(tweets)), random_state=seed).reset_index(drop=True)

    hasil = {}
    for annotator in ANNOTATORS:
        model = annotator_model(annotator)
        print(f"Mengirim {len(tweets)} unggahan ke {model} ...", flush=True)
        try:
            answers = annotate_batch(annotator, tweets["text"].tolist())
        except Exception as exc:  # noqa: BLE001 - model lain tetap dijalankan
            print(f"  gagal: {type(exc).__name__}: {str(exc)[:150]}")
            continue
        hasil[model] = []
        for raw in answers:
            pairs, error = validate_annotation(raw)
            hasil[model].append([pair_label(a, s) for a, s in pairs] if not error else [])
    if not hasil:
        raise SystemExit("Tidak ada model yang berhasil dihubungi. Periksa koneksi internet dan API key di .env.")

    for i, row in tweets.iterrows():
        votes = Counter(label for labels in hasil.values() for label in labels[i])
        final = sorted(label for label, n in votes.items() if n >= 2) or [UNIDENTIFIED]
        print("\n" + "=" * 90)
        print(f"[{i + 1}] {row['tweet_id']}  |  Kebijakan: {row['policy']}")
        print(f"    {' '.join(str(row['text']).split())}")
        print("-" * 90)
        for model, labels in hasil.items():
            print(f"    {model:18}: {' | '.join(labels[i]) or '(jawaban tidak valid)'}")
        print(f"    {'MAYORITAS (>= 2)':18}: {' | '.join(final)}")


def main(argv=None):
    settings.log_file.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=settings.log_file, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s", encoding="utf-8")
    args = _parser().parse_args(argv)

    if args.command == "annotate-sample":
        _annotate_sample(args.csv, args.jumlah, args.seed)
        return

    if args.command == "check-manual-labels":
        from .manual_labeling import read_sheet
        labels, problems = read_sheet(args.path)
        output = Path(args.path).with_suffix(".labels.csv")
        labels.to_csv(output, index=False, encoding="utf-8-sig")
        _print({"unggahan_berlabel": int(labels["tweet_id"].nunique()) if not labels.empty else 0,
                "pasangan_aspek_sentimen": len(labels), "distribusi_label": labels["label"].value_counts().to_dict(),
                "belum_valid": len(problems), "contoh_belum_valid": problems[:20], "tersimpan": str(output)})
        return

    initialize_database()

    if args.command == "init-db":
        print("Struktur basis data siap.")
        return

    if args.command in ("collect-day", "export-day"):
        from .manual_labeling import collect_day, day_range, export_for_annotators, fetch_day_tweets
        if args.command == "export-day" and not args.date:
            start_at = end_at = None
            label = "semua"
        else:
            start_at, end_at = day_range(args.date)
            label = args.date or (start_at + timedelta(hours=7)).strftime("%Y-%m-%d")
        excluded = set(args.exclude_policy or [])
        policies = [p for p in (args.policy or list(POLICY_KEYWORDS)) if p not in excluded]
        if not policies:
            raise ValueError("Tidak ada kebijakan yang dipilih.")
        result = {"tanggal_wib": label, "start_at_utc": start_at, "end_at_utc": end_at, "kebijakan": policies}
        if args.command == "collect-day":
            if not (settings.blipbird_api_key or settings.twitter_api_key):
                raise ValueError("Atur BLIPBIRD_API_KEY untuk pengambilan data X.")
            run_id = begin_pipeline_run("collect-day", {"policies": policies, "date": label})
            try:
                collected = collect_day(start_at, end_at, policies, settings.twitter_api_key, run_id, args.refetch,
                                        blipbird_key=settings.blipbird_api_key)
            except Exception as exc:
                fail_pipeline_run(run_id, exc)
                raise
            if collected["partial"]:
                set_pipeline_run_status(run_id, "partial", "sebagian halaman API gagal; jalankan ulang perintah yang sama")
            else:
                complete_pipeline_run(run_id)
            result.update({"run_id": run_id, "usage": collected["usage"], "partial": collected["partial"],
                           "duplikat": collected["duplikat"]})
        frame = fetch_day_tweets(start_at, end_at, policies)
        per_policy = frame["policy"].str.split(" | ", regex=False).explode().value_counts().to_dict() if len(frame) else {}
        result.update({"jumlah_unggahan_unik_tanpa_duplikat": len(frame), "per_kebijakan": per_policy})
        if args.command == "export-day":
            output = args.output or str(settings.output_dir / f"pelabelan_manual_{label}.xlsx")
            result["berkas"] = [str(f) for f in export_for_annotators(frame, output, args.annotator)]
        _print(result)
        return

    if args.command == "annotate-day":
        from .manual_labeling import day_range
        from .annotation_run import annotate_day
        from .storage import fetch_tweet_ids_in_range
        start_at, end_at = day_range(args.date) if args.date else (None, None)
        if args.ids_file:
            import pandas as pd
            tweet_ids = pd.read_csv(args.ids_file, dtype=str)["tweet_id"].dropna().str.strip().tolist()
        else:
            tweet_ids = fetch_tweet_ids_in_range(start_at, end_at, args.policy)
        if not tweet_ids:
            raise ValueError("Belum ada unggahan tersimpan untuk pilihan ini; jalankan collect-day terlebih dahulu.")
        label = Path(args.ids_file).stem if args.ids_file else (args.date or "semua")
        run_id = args.run_id or begin_pipeline_run("annotate-day", {"date": label, "policies": args.policy, "tweets": len(tweet_ids)})
        output = annotate_day(run_id, tweet_ids, args.output_dir or settings.output_dir / f"anotasi_{label}")
        print(f"run_id: {run_id}\nUnggahan: {len(tweet_ids)}\nHasil: {output}")
        return


if __name__ == "__main__":
    main()
