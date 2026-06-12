from __future__ import annotations

from pathlib import Path
import queue
import threading
from urllib.parse import urlparse

from django.conf import settings
from django.db import close_old_connections

from .models import DownloadJob, DownloadedFile, VideoInfo


MP3_QUALITIES = ("128", "192", "320")
DEFAULT_MP3_QUALITY = "192"
BEST_QUALITY = "best"
DEFAULT_MP4_HEIGHT = 720

_job_queue: queue.Queue[int] = queue.Queue()
_worker_started = False
_worker_lock = threading.Lock()


class DownloadError(Exception):
    pass


def validate_public_url(url: str) -> str:
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("http 또는 https URL만 입력할 수 있습니다.")
    return cleaned


def extract_mp4_heights(info: dict) -> list[int]:
    heights = {
        int(fmt["height"])
        for fmt in info.get("formats") or []
        if fmt.get("height") and fmt.get("vcodec") not in (None, "none")
    }
    return sorted(heights)


def default_mp4_quality(heights: list[int]) -> str:
    if not heights:
        return BEST_QUALITY
    below_or_equal = [height for height in heights if height <= DEFAULT_MP4_HEIGHT]
    if below_or_equal:
        return str(max(below_or_equal))
    return str(min(heights))


def analyze_video(url: str) -> VideoInfo:
    import yt_dlp

    cleaned = validate_public_url(url)
    opts = {
        "quiet": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": False,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(cleaned, download=False)
        sanitized = ydl.sanitize_info(info)

    heights = extract_mp4_heights(sanitized)
    raw_metadata = {
        "id": sanitized.get("id"),
        "extractor": sanitized.get("extractor"),
        "webpage_url": sanitized.get("webpage_url"),
        "uploader": sanitized.get("uploader"),
    }
    video, _ = VideoInfo.objects.update_or_create(
        url=cleaned,
        defaults={
            "title": sanitized.get("title") or "",
            "duration": sanitized.get("duration"),
            "thumbnail": sanitized.get("thumbnail") or "",
            "available_mp4_heights": heights,
            "raw_metadata": raw_metadata,
        },
    )
    return video


def build_ytdlp_options(job: DownloadJob) -> dict:
    output_dir = Path(settings.DOWNLOADS_ROOT)
    output_dir.mkdir(parents=True, exist_ok=True)
    outtmpl = str(output_dir / f"{job.id}-%(id)s.%(ext)s")

    opts = {
        "outtmpl": outtmpl,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [_progress_hook(job.id)],
        "postprocessor_hooks": [_postprocessor_hook(job.id)],
    }

    if job.format == DownloadJob.Format.MP3:
        quality = job.selected_quality if job.selected_quality in MP3_QUALITIES else DEFAULT_MP3_QUALITY
        opts.update(
            {
                "format": "bestaudio/best",
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": quality,
                    }
                ],
            }
        )
        return opts

    if job.selected_quality == BEST_QUALITY:
        format_selector = "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/best"
    else:
        height = int(job.selected_quality)
        format_selector = (
            f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height<={height}]+ba/"
            f"b[height<={height}]/best"
        )
    opts.update(
        {
            "format": format_selector,
            "merge_output_format": "mp4",
        }
    )
    return opts


def create_job(url: str, media_format: str, quality: str) -> DownloadJob:
    cleaned = validate_public_url(url)
    if media_format not in DownloadJob.Format.values:
        raise ValueError("지원하지 않는 포맷입니다.")

    if media_format == DownloadJob.Format.MP3:
        quality = quality if quality in MP3_QUALITIES else DEFAULT_MP3_QUALITY
    elif quality != BEST_QUALITY:
        try:
            parsed_quality = int(quality)
        except (TypeError, ValueError):
            raise ValueError("지원하지 않는 MP4 화질입니다.") from None
        if parsed_quality <= 0:
            raise ValueError("지원하지 않는 MP4 화질입니다.")
        quality = str(parsed_quality)

    title = VideoInfo.objects.filter(url=cleaned).values_list("title", flat=True).first() or ""
    job = DownloadJob.objects.create(
        url=cleaned,
        title=title,
        format=media_format,
        selected_quality=quality,
    )
    enqueue_job(job.id)
    return job


def enqueue_job(job_id: int) -> None:
    start_worker()
    _job_queue.put(job_id)


def start_worker() -> None:
    global _worker_started
    if getattr(settings, "DISABLE_DOWNLOAD_WORKER", False):
        return
    with _worker_lock:
        if _worker_started:
            return
        thread = threading.Thread(target=_worker_loop, name="download-worker", daemon=True)
        thread.start()
        _worker_started = True


def recover_interrupted_jobs() -> None:
    DownloadJob.objects.filter(
        status__in=[
            DownloadJob.Status.QUEUED,
            DownloadJob.Status.RUNNING,
            DownloadJob.Status.POSTPROCESSING,
        ]
    ).update(status=DownloadJob.Status.FAILED, error="서버 재시작으로 작업이 중단되었습니다.")


def _worker_loop() -> None:
    while True:
        job_id = _job_queue.get()
        try:
            close_old_connections()
            _run_job(job_id)
        finally:
            close_old_connections()
            _job_queue.task_done()


def _run_job(job_id: int) -> None:
    import yt_dlp

    job = DownloadJob.objects.get(pk=job_id)
    _update_job(job_id, status=DownloadJob.Status.RUNNING, progress=1, error="")

    try:
        opts = build_ytdlp_options(job)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(job.url, download=True)
            sanitized = ydl.sanitize_info(info)

        final_file = _find_final_file(job)
        if not final_file:
            raise DownloadError("완료된 파일을 찾을 수 없습니다.")

        title = sanitized.get("title") or job.title or final_file.stem
        DownloadedFile.objects.update_or_create(
            job_id=job_id,
            defaults={
                "title": title,
                "format": job.format,
                "quality": job.selected_quality,
                "filename": final_file.name,
                "path": str(final_file),
                "size": final_file.stat().st_size,
            },
        )
        DownloadJob.objects.filter(pk=job_id).update(
            title=title,
            status=DownloadJob.Status.COMPLETED,
            progress=100,
            error="",
        )
    except Exception as exc:
        DownloadJob.objects.filter(pk=job_id).update(
            status=DownloadJob.Status.FAILED,
            error=str(exc),
        )


def _progress_hook(job_id: int):
    def hook(data: dict) -> None:
        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            downloaded = data.get("downloaded_bytes") or 0
            progress = 1
            if total:
                progress = max(1, min(95, int(downloaded * 95 / total)))
            _update_job(job_id, status=DownloadJob.Status.RUNNING, progress=progress)
        elif status == "finished":
            _update_job(job_id, status=DownloadJob.Status.POSTPROCESSING, progress=96)

    return hook


def _postprocessor_hook(job_id: int):
    def hook(data: dict) -> None:
        if data.get("status") in {"started", "processing"}:
            _update_job(job_id, status=DownloadJob.Status.POSTPROCESSING, progress=97)
        elif data.get("status") == "finished":
            _update_job(job_id, status=DownloadJob.Status.POSTPROCESSING, progress=99)

    return hook


def _update_job(job_id: int, **fields) -> None:
    DownloadJob.objects.filter(pk=job_id).update(**fields)


def _find_final_file(job: DownloadJob) -> Path | None:
    output_dir = Path(settings.DOWNLOADS_ROOT)
    preferred_ext = job.format
    candidates = sorted(output_dir.glob(f"{job.id}-*"), key=lambda path: path.stat().st_mtime, reverse=True)
    for candidate in candidates:
        if candidate.is_file() and candidate.suffix.lower() == f".{preferred_ext}":
            return candidate
    for candidate in candidates:
        if candidate.is_file() and not candidate.name.endswith((".part", ".ytdl")):
            return candidate
    return None
