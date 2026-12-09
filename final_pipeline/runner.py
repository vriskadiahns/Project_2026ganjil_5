"""Eksekusi tahapan pipeline dengan pencatatan status.

Status tahapan: running, success, failed, retry, dan skipped. Tahapan yang gagal dicoba lagi
otomatis hingga STAGE_MAX_RETRIES kali dengan status `retry`. Saat run dilanjutkan dengan
--run-id, tahapan yang sudah success dipakai ulang; tahapan yang sebelumnya gagal atau
terhenti dijalankan kembali dengan status `retry`, dan seluruh tahapan sesudahnya ikut
dijalankan ulang agar keluarannya konsisten.
"""
from dataclasses import dataclass, field
import logging
from typing import Any, Optional

from .settings import settings
from .storage import begin_stage, finish_stage, log_event, stage_status

LOG = logging.getLogger(__name__)


@dataclass
class StageResult:
    """Keluaran tahapan. status='failed' tanpa exception dipakai untuk kegagalan sebagian
    (misalnya respons API tidak lengkap) agar data yang sudah diperoleh tetap diproses."""
    value: Any = None
    output_count: Optional[int] = None
    status: str = "success"
    metadata: dict = field(default_factory=dict)
    error: Optional[str] = None


class StageRunner:
    def __init__(self, run_id, max_retries=None, echo=True):
        self.run_id = run_id
        self.max_retries = settings.stage_max_retries if max_retries is None else max_retries
        self.cascade = False
        self.partial = False
        self.echo = echo

    def _say(self, message):
        LOG.info(message)
        if self.echo:
            print(message, flush=True)

    def skip(self, name, reason):
        begin_stage(self.run_id, name, 0)
        finish_stage(self.run_id, name, "skipped", metadata={"reason": reason})
        log_event(self.run_id, name, "INFO", "stage skipped", {"reason": reason})
        self._say(f"[{name}] skipped: {reason}")

    def run(self, name, fn, input_count=None):
        previous, attempt = stage_status(self.run_id, name)
        if previous == "success" and not self.cascade:
            log_event(self.run_id, name, "INFO", "stage reused during resume", {"reason": "valid prior output in this run"})
            self._say(f"[{name}] success sebelumnya dipakai ulang")
            return None
        self.cascade = True
        status = "retry" if previous in ("failed", "running", "retry") else "running"
        attempt = attempt + 1 if previous else 1
        tries = 0
        while True:
            begin_stage(self.run_id, name, input_count() if callable(input_count) else input_count, status=status, attempt=attempt)
            self._say(f"[{name}] {status} (percobaan {attempt})")
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 - seluruh error dicatat
                if tries < self.max_retries:
                    tries += 1
                    finish_stage(self.run_id, name, "failed", error=exc)
                    log_event(self.run_id, name, "WARNING", "stage failed; retrying", {"error": str(exc), "attempt": attempt})
                    status, attempt = "retry", attempt + 1
                    continue
                finish_stage(self.run_id, name, "failed", error=exc)
                log_event(self.run_id, name, "ERROR", "stage failed", {"error": str(exc), "attempt": attempt})
                self._say(f"[{name}] failed: {exc}")
                raise
            if not isinstance(result, StageResult):
                result = StageResult(result, len(result) if hasattr(result, "__len__") else None)
            finish_stage(self.run_id, name, result.status, result.output_count, error=result.error, metadata=result.metadata)
            if result.status == "failed":
                self.partial = True
                log_event(self.run_id, name, "ERROR", "stage partial", {"error": result.error, **result.metadata})
                self._say(f"[{name}] failed (sebagian): {result.error}")
            else:
                self._say(f"[{name}] success, output={result.output_count}")
            return result.value
