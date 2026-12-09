"""Menjalankan anotasi tiga LLM per batch, menghitung kesepakatannya, dan membentuk label akhir LLM.

Tahapan: anotasi_groq -> anotasi_gemini -> anotasi_qwen -> kesepakatan -> label_akhir.
(Slot "groq" diisi Gemini 3.5 Flash, "gemini" diisi Gemma 4 31B, "qwen" diisi Qwen 3.8 27B.)
"""
from pathlib import Path

import pandas as pd

from .agreement import overall_fleiss, common_valid_ids, interpret_kappa, overall_agreement, pairwise_agreement
from .annotation import QuotaExhausted, annotate_batch, annotator_signature, validate_annotation
from .labels import make_final_labels
from .quality import annotation_quality
from .runner import StageResult, StageRunner
from .settings import ANNOTATORS, ASPECTS, settings
from .storage import (
    complete_pipeline_run, fetch_annotation_map, fetch_tweets_for_annotation, log_event,
    save_annotation, set_pipeline_run_status, write_metrics, write_quality_metrics,
)


def llm_agreement(annotations, output_dir, aspects=None):
    """Fleiss' Kappa gabungan tiga LLM (ukuran utama) dan metrik berpasangan sebagai pelengkap."""
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    overall = overall_agreement(annotations, ANNOTATORS, aspects=aspects or ASPECTS)
    pairwise = pairwise_agreement(annotations)
    table = pd.DataFrame(overall)
    table["interpretasi"] = [interpret_kappa(v) if m.endswith("kappa") else "" for v, m in zip(table["value"], table["metric_name"])]
    table.to_csv(Path(output_dir) / "kesepakatan_tiga_llm_fleiss.csv", index=False)
    paired = pd.DataFrame(pairwise)
    paired["interpretasi"] = [interpret_kappa(v) if m == "cohen_kappa" else "" for v, m in zip(paired["value"], paired["metric_name"])]
    paired.to_csv(Path(output_dir) / "kesepakatan_llm_berpasangan.csv", index=False)
    return overall + pairwise


def _annotate(annotator, run_id, tweet_ids=None, echo=True):
    """Anotasi unggahan yang belum memiliki hasil valid dari model dan pedoman yang sedang dipakai.

    Unggahan dikirim per batch (ANNOTATION_BATCH_SIZE) dan hasil tiap batch langsung disimpan,
    sehingga proses yang berhenti (misalnya kuota harian habis) dapat dilanjutkan.
    """
    tweets = fetch_tweets_for_annotation(tweet_ids)
    done = set(fetch_annotation_map(annotator, [t["tweet_id"] for t in tweets]))
    pending = [t for t in tweets if t["tweet_id"] not in done]
    model, version = annotator_signature(annotator)
    size = max(1, int(settings.annotation_batch_size))
    records, total, stopped = [], len(pending), None
    streak, max_streak = 0, max(1, int(settings.annotation_max_consecutive_failures))
    if echo:
        print(f"[anotasi_{annotator}] model {model}, pedoman {version}: {total} unggahan "
              f"({len(done)} sudah ada), batch {size}", flush=True)
    for start in range(0, total, size):
        batch = pending[start:start + size]
        try:
            answers = annotate_batch(annotator, [t["text"] for t in batch])
        except QuotaExhausted as exc:
            stopped = str(exc)
            log_event(run_id, f"anotasi_{annotator}", "WARNING", "quota exhausted", {"error": stopped})
            break
        except Exception as exc:  # noqa: BLE001 - satu batch gagal tidak menghentikan proses
            answers = [{"error": str(exc)} for _ in batch]
            streak += 1
        else:
            streak = 0
        for tweet, raw in zip(batch, answers):
            pairs, error = validate_annotation(raw)
            status = "failed" if error else "success"
            save_annotation(tweet["tweet_id"], annotator, pairs, raw, status, run_id, model, version)
            records.append((tweet["tweet_id"], annotator, pairs, raw, status))
            if error:
                log_event(run_id, f"anotasi_{annotator}", "WARNING", "annotation failed", {"tweet_id": tweet["tweet_id"], "error": error})
        if echo:
            print(f"[anotasi_{annotator}] {min(start + size, total)}/{total}", flush=True)
        if streak >= max_streak:
            stopped = (f"{streak} batch berturut-turut gagal karena gangguan server; dihentikan untuk menghemat kuota. "
                       f"Error terakhir: {answers[0].get('error', '')[:200]}")
            log_event(run_id, f"anotasi_{annotator}", "WARNING", "server busy, stopped", {"error": stopped})
            if echo:
                print(f"[anotasi_{annotator}] {stopped}", flush=True)
            break
    write_quality_metrics(run_id, f"anotasi_{annotator}", annotation_quality(records))
    failed = sum(r[4] != "success" for r in records)
    remaining = total - len(records)
    problems = []
    if failed:
        problems.append(f"{failed} unggahan gagal dianotasi")
    if stopped:
        reason = "server sedang sibuk" if "gangguan server" in stopped else "kuota habis"
        problems.append(f"{remaining} unggahan belum dianotasi karena {reason}")
    message = "; ".join(problems) + "; jalankan ulang perintah yang sama untuk melanjutkan" if problems else None
    return StageResult(records, len(records), "failed" if problems else "success",
                       {"failed": failed, "remaining": remaining, "model": model, "guideline_version": version}, message)


def annotate_day(run_id, tweet_ids, output_dir, echo=True):
    """Anotasi tiga LLM, Fleiss' Kappa tiga LLM, dan label akhir LLM (disimpan ke berkas CSV)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    runner = StageRunner(run_id, echo=echo)
    state = {}
    try:
        for annotator in ANNOTATORS:
            runner.run(f"anotasi_{annotator}", lambda a=annotator: _annotate(a, run_id, tweet_ids, echo), len(tweet_ids))

        def agreement():
            state["annotations"] = {name: fetch_annotation_map(name, tweet_ids) for name in ANNOTATORS}
            metrics = llm_agreement(state["annotations"], output_dir)
            write_metrics(metrics, run_id)
            value = overall_fleiss(metrics)
            return StageResult(metrics, len(common_valid_ids(state["annotations"])),
                               metadata={"fleiss_kappa": value, "interpretasi": interpret_kappa(value)})

        def final_label():
            annotations = state.get("annotations") or {name: fetch_annotation_map(name, tweet_ids) for name in ANNOTATORS}
            state["annotations"] = annotations
            final, status = make_final_labels(pd.DataFrame(fetch_tweets_for_annotation(tweet_ids)), annotations)
            final.to_csv(output_dir / "label_akhir_llm.csv", index=False, encoding="utf-8-sig")
            pd.Series(status, name="status_akhir").rename_axis("tweet_id").to_csv(output_dir / "status_label_akhir_llm.csv")
            state["final"] = final
            return StageResult(final, len(final))

        runner.run("kesepakatan", agreement)
        runner.run("label_akhir", final_label)
    except Exception as exc:
        set_pipeline_run_status(run_id, "partial", exc)
        raise
    if runner.partial:
        set_pipeline_run_status(run_id, "partial", "sebagian anotasi gagal; jalankan ulang perintah yang sama")
    else:
        complete_pipeline_run(run_id)
    return output_dir
