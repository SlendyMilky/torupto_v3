import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
from threading import Lock
from typing import Callable, Optional


LOGGER = logging.getLogger("bot.download_runtime")
DOWNLOAD_ROOT = "./download"
DEFAULT_HTTP_TIMEOUT = (5, 30)
MAX_DOWNLOAD_RETRIES = int(os.getenv("DOWNLOAD_MAX_RETRIES", "2"))
MAX_CONCURRENT_DOWNLOADS = int(os.getenv("DOWNLOAD_MAX_CONCURRENCY", "3"))
TRANSIENT_ERROR_MARKERS = (
    "timed out",
    "timeout",
    "429",
    "too many requests",
    "temporarily unavailable",
    "connection reset",
    "connection aborted",
    "network is unreachable",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
)

os.makedirs(DOWNLOAD_ROOT, exist_ok=True)

_download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
_active_job_dirs: set[str] = set()
_active_job_lock = Lock()
_metrics = Counter()


@dataclass
class DownloadJob:
    job_id: str
    module_name: str
    user_id: int
    job_dir: str
    started_at: float


def _job_event(logger: logging.Logger, event: str, **fields):
    payload = {"event": event, **fields}
    logger.info(json.dumps(payload, ensure_ascii=True))


def _mark_active(job_dir: str):
    with _active_job_lock:
        _active_job_dirs.add(os.path.abspath(job_dir))


def _mark_inactive(job_dir: str):
    with _active_job_lock:
        _active_job_dirs.discard(os.path.abspath(job_dir))


def get_active_job_dirs() -> set[str]:
    with _active_job_lock:
        return set(_active_job_dirs)


def get_metrics_snapshot() -> dict:
    return dict(_metrics)


def create_job(module_name: str, user_id: int) -> DownloadJob:
    job_id = uuid.uuid4().hex[:10]
    job_dir = tempfile.mkdtemp(prefix=f"{module_name}-{job_id}-", dir=DOWNLOAD_ROOT)
    _mark_active(job_dir)
    _metrics["jobs_started"] += 1
    _job_event(LOGGER, "job_started", job_id=job_id, module=module_name, user_id=user_id, job_dir=job_dir)
    return DownloadJob(
        job_id=job_id,
        module_name=module_name,
        user_id=user_id,
        job_dir=job_dir,
        started_at=time.time(),
    )


def cleanup_job(job: DownloadJob):
    _mark_inactive(job.job_dir)
    shutil.rmtree(job.job_dir, ignore_errors=True)
    _metrics["job_dirs_cleaned"] += 1


def classify_error(error: Exception) -> str:
    text = strip_ansi(str(error)).lower()
    if isinstance(error, asyncio.TimeoutError):
        return "timeout"
    if any(marker in text for marker in TRANSIENT_ERROR_MARKERS):
        return "transient_network"
    if "unsupported url" in text or "unsupported" in text:
        return "unsupported_url"
    if (
        "sign in" in text
        or "private video" in text
        or "empty media response" in text
        or "csrf token" in text
        or "cookies-from-browser" in text
    ):
        return "access_restricted"
    if "file too big" in text:
        return "file_too_big"
    return "unexpected"


def strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def format_bytes(value: Optional[float]) -> str:
    if value is None:
        return "?"
    size = float(value)
    units = ["B", "KB", "MB", "GB", "TB"]
    unit_index = 0
    while size >= 1024 and unit_index < len(units) - 1:
        size /= 1024
        unit_index += 1
    return f"{size:.1f}{units[unit_index]}"


def format_speed(value: Optional[float]) -> str:
    if value is None:
        return "?"
    return f"{format_bytes(value)}/s"


class DownloadProgressTracker:
    def __init__(self):
        self._lock = Lock()
        self._status = "starting"
        self._downloaded_bytes = None
        self._total_bytes = None
        self._speed = None
        self._eta = None

    def hook(self, progress_data: dict):
        with self._lock:
            self._status = progress_data.get("status", self._status)
            self._downloaded_bytes = progress_data.get("downloaded_bytes", self._downloaded_bytes)
            self._total_bytes = progress_data.get("total_bytes") or progress_data.get("total_bytes_estimate") or self._total_bytes
            self._speed = progress_data.get("speed", self._speed)
            self._eta = progress_data.get("eta", self._eta)

    def status_line(self) -> str:
        with self._lock:
            if self._status == "finished":
                return "100% - processing..."
            if self._downloaded_bytes is None and self._total_bytes is None:
                return "Preparing stream..."
            downloaded = format_bytes(self._downloaded_bytes)
            total = format_bytes(self._total_bytes)
            percent = "?"
            if self._downloaded_bytes is not None and self._total_bytes:
                percent = f"{(self._downloaded_bytes / self._total_bytes) * 100:.1f}%"
            eta = f"{int(self._eta)}s" if self._eta is not None else "?"
            speed = format_speed(self._speed)
            return f"{percent} - {downloaded}/{total} - {speed} - ETA {eta}"


class StatusAnimator:
    FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]

    def __init__(self, update_func: Callable[[str], asyncio.Future], base_text: str, detail_supplier: Optional[Callable[[], str]] = None, interval_seconds: float = 1.1):
        self._update_func = update_func
        self._base_text = base_text
        self._detail_supplier = detail_supplier
        self._interval_seconds = interval_seconds
        self._task: Optional[asyncio.Task] = None
        self._running = False
        self._last_sent = ""

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self, final_text: Optional[str] = None):
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if final_text:
            await self._update_func(final_text)

    async def _loop(self):
        frame_index = 0
        while self._running:
            frame = self.FRAMES[frame_index % len(self.FRAMES)]
            detail_line = self._detail_supplier() if self._detail_supplier else ""
            text = f"{frame} {self._base_text}"
            if detail_line:
                text += f"\n{detail_line}"
            if text != self._last_sent:
                await self._update_func(text)
                self._last_sent = text
            frame_index += 1
            await asyncio.sleep(self._interval_seconds)


def is_retryable_error(error: Exception) -> bool:
    return classify_error(error) in {"timeout", "transient_network"}


async def run_blocking(callable_obj: Callable, *args, timeout: Optional[float] = None, with_semaphore: bool = True, **kwargs):
    async def _invoke():
        return await asyncio.to_thread(callable_obj, *args, **kwargs)

    if with_semaphore:
        async with _download_semaphore:
            if timeout:
                return await asyncio.wait_for(_invoke(), timeout=timeout)
            return await _invoke()
    if timeout:
        return await asyncio.wait_for(_invoke(), timeout=timeout)
    return await _invoke()


async def retry_with_backoff(operation_name: str, operation: Callable[[], asyncio.Future], logger: logging.Logger):
    last_error = None
    max_attempts = MAX_DOWNLOAD_RETRIES + 1
    for attempt in range(1, max_attempts + 1):
        try:
            result = await operation()
            if attempt > 1:
                _metrics[f"{operation_name}_recovered"] += 1
            return result
        except Exception as error:
            last_error = error
            if attempt == max_attempts or not is_retryable_error(error):
                break
            _metrics[f"{operation_name}_retries"] += 1
            delay = 0.8 * attempt
            logger.warning("Retrying %s after error: %s (attempt %s/%s)", operation_name, error, attempt, max_attempts)
            await asyncio.sleep(delay)
    raise last_error


@asynccontextmanager
async def job_scope(module_name: str, user_id: int, logger: logging.Logger):
    job = create_job(module_name=module_name, user_id=user_id)
    try:
        yield job
        duration_ms = int((time.time() - job.started_at) * 1000)
        _metrics["jobs_succeeded"] += 1
        _job_event(logger, "job_succeeded", job_id=job.job_id, module=job.module_name, user_id=job.user_id, duration_ms=duration_ms)
    except Exception as error:
        duration_ms = int((time.time() - job.started_at) * 1000)
        category = classify_error(error)
        _metrics["jobs_failed"] += 1
        _metrics[f"jobs_failed_{category}"] += 1
        _job_event(
            logger,
            "job_failed",
            job_id=job.job_id,
            module=job.module_name,
            user_id=job.user_id,
            duration_ms=duration_ms,
            error_category=category,
            error=str(error),
        )
        raise
    finally:
        cleanup_job(job)
