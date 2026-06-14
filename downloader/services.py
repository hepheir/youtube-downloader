from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import close_old_connections
from django.utils import timezone

from .models import DownloadJob, DownloadedFile, VideoInfo


MP3_QUALITIES = ("128", "192", "320")
DEFAULT_MP3_QUALITY = "192"
BEST_QUALITY = "best"
DEFAULT_MP4_HEIGHT = 720
MAX_FILENAME_LENGTH = 180

_job_queue: queue.Queue[int] = queue.Queue()
_worker_started = False
_worker_lock = threading.Lock()
_live_processes: dict[int, subprocess.Popen] = {}
_live_processes_lock = threading.Lock()
_live_recorders: dict[int, threading.Event] = {}
_live_recorders_lock = threading.Lock()


class DownloadError(Exception):
    pass


@dataclass(frozen=True)
class HlsSegment:
    sequence: int
    url: str
    duration: float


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


def extract_live_hls_formats(info: dict) -> list[dict]:
    formats = []
    for fmt in info.get("formats") or []:
        url = fmt.get("url") or ""
        manifest_url = fmt.get("manifest_url") or ""
        height = fmt.get("height")
        if fmt.get("protocol") != "m3u8_native" or not height:
            continue
        if "playlist_type/DVR" not in url and "playlist_type/DVR" not in manifest_url:
            continue
        formats.append(
            {
                "format_id": fmt.get("format_id"),
                "height": int(height),
                "url": url,
                "manifest_url": manifest_url,
                "protocol": fmt.get("protocol"),
            }
        )
    return sorted(formats, key=lambda item: item["height"])


def default_mp4_quality(heights: list[int]) -> str:
    if not heights:
        return BEST_QUALITY
    below_or_equal = [height for height in heights if height <= DEFAULT_MP4_HEIGHT]
    if below_or_equal:
        return str(max(below_or_equal))
    return str(min(heights))


def is_active_live(video: VideoInfo) -> bool:
    metadata = video.raw_metadata or {}
    return bool(metadata.get("is_live")) or metadata.get("live_status") == "is_live"


def is_upcoming_live(video: VideoInfo) -> bool:
    metadata = video.raw_metadata or {}
    return metadata.get("live_status") == "is_upcoming"


def live_status_label(video: VideoInfo) -> str:
    if is_active_live(video):
        return "진행 중인 라이브"
    if is_upcoming_live(video):
        return "예정된 라이브"
    if (video.raw_metadata or {}).get("was_live"):
        return "종료된 라이브 아카이브"
    return "일반 영상"


def supports_live_dvr(video: VideoInfo) -> bool:
    return bool((video.raw_metadata or {}).get("supports_live_dvr"))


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
    live_hls_formats = extract_live_hls_formats(sanitized)
    raw_metadata = {
        "id": sanitized.get("id"),
        "extractor": sanitized.get("extractor"),
        "webpage_url": sanitized.get("webpage_url"),
        "uploader": sanitized.get("uploader"),
        "is_live": sanitized.get("is_live"),
        "live_status": sanitized.get("live_status"),
        "release_timestamp": sanitized.get("release_timestamp"),
        "was_live": sanitized.get("was_live"),
        "availability": sanitized.get("availability"),
        "supports_live_dvr": bool(live_hls_formats),
        "live_hls_formats": live_hls_formats,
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


def _mp4_format_selector(quality: str) -> str:
    if quality == BEST_QUALITY:
        return "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/best"

    height = int(quality)
    return (
        f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/"
        f"bv*[height<={height}]+ba/"
        f"b[height<={height}]/best"
    )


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

    opts.update(
        {
            "format": _mp4_format_selector(job.selected_quality),
            "merge_output_format": "mp4",
        }
    )
    return opts


def build_live_ytdlp_command(job: DownloadJob) -> list[str]:
    output_dir = Path(settings.DOWNLOADS_ROOT)
    output_dir.mkdir(parents=True, exist_ok=True)
    outtmpl = str(output_dir / f"{job.id}-%(id)s.%(ext)s")
    command = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--no-playlist",
        "--quiet",
        "--no-warnings",
        "--newline",
        "--format",
        _mp4_format_selector(job.selected_quality),
        "--merge-output-format",
        "mp4",
        "--hls-use-mpegts",
        "--output",
        outtmpl,
    ]

    if job.live_mode == DownloadJob.LiveMode.WAIT_START:
        command.extend(["--wait-for-video", "30-60"])
    elif job.live_mode == DownloadJob.LiveMode.FROM_START:
        command.extend(
            [
                "--hls-prefer-native",
                "--concurrent-fragments",
                str(settings.LIVE_CONCURRENT_FRAGMENTS),
                "--live-from-start",
            ]
        )
    elif job.live_mode == DownloadJob.LiveMode.REWIND_MINUTES:
        seconds = int(job.rewind_minutes or 0) * 60
        command.extend(["--download-sections", f"*-{seconds}-999999"])

    command.append(job.url)
    return command


def quality_label(media_format: str, quality: str) -> str:
    if media_format == DownloadJob.Format.MP3:
        selected = quality if quality in MP3_QUALITIES else DEFAULT_MP3_QUALITY
        return f"mp3-{selected}kbps"
    if quality == BEST_QUALITY:
        return "mp4-best"
    return f"mp4-{int(quality)}p"


def safe_filename_stem(title: str, fallback: str) -> str:
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", title or "")
    stem = re.sub(r"\s+", " ", stem).strip(" .")
    stem = re.sub(r"_+", "_", stem).strip(" ._")
    return stem or fallback


def build_display_filename(job: DownloadJob, title: str, extension: str) -> str:
    ext = extension.lower().lstrip(".") or job.format
    suffix = f" [{quality_label(job.format, job.selected_quality)}]"
    fallback = f"video-{job.id}"
    max_stem_length = MAX_FILENAME_LENGTH - len(suffix) - len(ext) - 1
    stem = safe_filename_stem(title, fallback)
    if len(stem) > max_stem_length:
        stem = stem[:max_stem_length].rstrip(" .")
    return f"{stem}{suffix}.{ext}"


def unique_path(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix
    for index in range(2, 1000):
        extra = f" ({index})"
        max_stem_length = MAX_FILENAME_LENGTH - len(extra) - len(suffix)
        truncated = stem[:max_stem_length].rstrip(" .")
        candidate = directory / f"{truncated}{extra}{suffix}"
        if not candidate.exists():
            return candidate
    raise DownloadError("사용 가능한 파일명을 만들 수 없습니다.")


def rename_completed_file(job: DownloadJob, source: Path, title: str) -> Path:
    filename = build_display_filename(job, title, source.suffix)
    target = unique_path(source.parent, filename)
    if source == target:
        return source
    source.rename(target)
    return target


def create_job(
    url: str,
    media_format: str,
    quality: str,
    job_type: str = DownloadJob.JobType.VIDEO,
    live_mode: str = "",
    rewind_minutes: str | int | None = None,
    use_fast_catchup: bool = False,
) -> DownloadJob:
    cleaned = validate_public_url(url)
    if job_type not in DownloadJob.JobType.values:
        raise ValueError("지원하지 않는 작업 유형입니다.")
    if media_format not in DownloadJob.Format.values:
        raise ValueError("지원하지 않는 포맷입니다.")
    if job_type == DownloadJob.JobType.LIVE and media_format != DownloadJob.Format.MP4:
        raise ValueError("라이브 스트리밍은 MP4 녹화만 지원합니다.")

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

    parsed_rewind_minutes = None
    if job_type == DownloadJob.JobType.LIVE:
        if live_mode not in DownloadJob.LiveMode.values:
            raise ValueError("지원하지 않는 라이브 녹화 방식입니다.")
        if live_mode == DownloadJob.LiveMode.REWIND_MINUTES:
            try:
                parsed_rewind_minutes = int(rewind_minutes or 0)
            except (TypeError, ValueError):
                raise ValueError("몇 분 전부터 녹화할지 숫자로 입력해 주세요.") from None
            if parsed_rewind_minutes <= 0:
                raise ValueError("몇 분 전부터 녹화할지 1분 이상으로 입력해 주세요.")
    else:
        live_mode = ""
        use_fast_catchup = False

    video = VideoInfo.objects.filter(url=cleaned).first()
    title = video.title if video else ""
    if not video or not supports_live_dvr(video):
        use_fast_catchup = False
    if live_mode not in {DownloadJob.LiveMode.FROM_START, DownloadJob.LiveMode.REWIND_MINUTES}:
        use_fast_catchup = False

    job = DownloadJob.objects.create(
        url=cleaned,
        title=title,
        job_type=job_type,
        format=media_format,
        selected_quality=quality,
        live_mode=live_mode,
        rewind_minutes=parsed_rewind_minutes,
        use_fast_catchup=use_fast_catchup,
    )
    enqueue_job(job.id)
    return job


def stop_live_job(job_id: int) -> DownloadJob:
    job = DownloadJob.objects.get(pk=job_id)
    if job.job_type != DownloadJob.JobType.LIVE:
        raise ValueError("라이브 녹화 작업만 중지할 수 있습니다.")
    if job.status not in {DownloadJob.Status.RUNNING, DownloadJob.Status.STOPPING}:
        raise ValueError("실행 중인 라이브 녹화만 중지할 수 있습니다.")

    now = timezone.now()
    DownloadJob.objects.filter(pk=job_id).update(status=DownloadJob.Status.STOPPING, stop_requested_at=now)
    with _live_processes_lock:
        process = _live_processes.get(job_id)
    if process and process.poll() is None:
        _request_process_stop(process)
    with _live_recorders_lock:
        stop_event = _live_recorders.get(job_id)
    if stop_event:
        stop_event.set()
    job.refresh_from_db()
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
            DownloadJob.Status.STOPPING,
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
    job = DownloadJob.objects.get(pk=job_id)
    if job.job_type == DownloadJob.JobType.LIVE:
        if _should_use_fast_catchup(job):
            _run_fast_catchup_live_job(job_id)
            return
        _run_live_job(job_id)
        return

    import yt_dlp

    _update_job(job_id, status=DownloadJob.Status.RUNNING, progress=1, error="")

    try:
        opts = build_ytdlp_options(job)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(job.url, download=True)
            sanitized = ydl.sanitize_info(info)

        downloaded_file = _find_final_file(job)
        if not downloaded_file:
            raise DownloadError("완료된 파일을 찾을 수 없습니다.")

        title = sanitized.get("title") or job.title or downloaded_file.stem
        final_file = rename_completed_file(job, downloaded_file, title)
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


def _should_use_fast_catchup(job: DownloadJob) -> bool:
    return job.use_fast_catchup and job.live_mode in {
        DownloadJob.LiveMode.FROM_START,
        DownloadJob.LiveMode.REWIND_MINUTES,
    }


def _run_fast_catchup_live_job(job_id: int) -> None:
    job = DownloadJob.objects.get(pk=job_id)
    _update_job(job_id, status=DownloadJob.Status.RUNNING, progress=5, error="", live_recorded_seconds=0)
    stop_event = threading.Event()
    with _live_recorders_lock:
        _live_recorders[job_id] = stop_event

    try:
        output_path, recorded_seconds = _record_hls_live(job, stop_event)
        if not output_path:
            raise DownloadError("완료된 라이브 녹화 조각을 찾을 수 없습니다.")

        with _live_recorders_lock:
            _live_recorders.pop(job_id, None)

        job.refresh_from_db()
        final_status = DownloadJob.Status.STOPPED if job.status == DownloadJob.Status.STOPPING else DownloadJob.Status.COMPLETED
        _update_job(job_id, status=DownloadJob.Status.POSTPROCESSING, progress=96)
        final_file = rename_completed_file(job, output_path, job.title or output_path.stem)
        DownloadedFile.objects.update_or_create(
            job_id=job_id,
            defaults={
                "title": job.title or final_file.stem,
                "format": job.format,
                "quality": job.selected_quality,
                "filename": final_file.name,
                "path": str(final_file),
                "size": final_file.stat().st_size,
            },
        )
        DownloadJob.objects.filter(pk=job_id).update(
            status=final_status,
            progress=100,
            error="",
            live_recorded_seconds=recorded_seconds,
        )
    except Exception as exc:
        stop_event.set()
        with _live_recorders_lock:
            _live_recorders.pop(job_id, None)
        DownloadJob.objects.filter(pk=job_id).update(status=DownloadJob.Status.FAILED, error=str(exc))


def _record_hls_live(job: DownloadJob, stop_event: threading.Event) -> tuple[Path | None, int]:
    output_dir = Path(settings.DOWNLOADS_ROOT)
    segment_dir = output_dir / f"{job.id}-segments"
    segment_dir.mkdir(parents=True, exist_ok=True)
    downloaded: dict[int, tuple[Path, float]] = {}
    attempted: set[int] = set()
    initial_selection_done = False
    endlist_seen = False
    playlist_url = _select_live_hls_playlist_url(job)
    if not playlist_url:
        raise DownloadError("빠른 따라잡기에 사용할 DVR HLS 포맷을 찾을 수 없습니다.")

    while not stop_event.is_set():
        job.refresh_from_db(fields=["status"])
        if job.status == DownloadJob.Status.STOPPING:
            stop_event.set()
            break

        try:
            playlist_text = _fetch_text(playlist_url)
        except DownloadError:
            refreshed_url = _refresh_live_hls_playlist_url(job)
            if not refreshed_url or refreshed_url == playlist_url:
                raise
            playlist_url = refreshed_url
            playlist_text = _fetch_text(playlist_url)

        segments, endlist_seen = parse_hls_playlist(playlist_text, playlist_url)
        if not segments:
            if endlist_seen:
                break
            stop_event.wait(2)
            continue

        if not initial_selection_done:
            selected = _initial_hls_segments_for_job(job, segments)
            initial_selection_done = True
        else:
            selected = segments

        pending = [segment for segment in selected if segment.sequence not in downloaded and segment.sequence not in attempted]
        for segment in pending:
            attempted.add(segment.sequence)

        if pending:
            for segment, path in _download_hls_segments(pending, segment_dir, stop_event):
                downloaded[segment.sequence] = (path, segment.duration)
                recorded_seconds = int(sum(duration for _, duration in downloaded.values()))
                _update_job(job.id, live_recorded_seconds=recorded_seconds)

        if endlist_seen:
            break
        stop_event.wait(2)

    if not downloaded:
        return None, 0

    output_path = output_dir / f"{job.id}-hls.mp4"
    _merge_hls_segments([downloaded[key][0] for key in sorted(downloaded)], output_path)
    recorded_seconds = int(sum(downloaded[key][1] for key in downloaded))
    return output_path, recorded_seconds


def _select_live_hls_playlist_url(job: DownloadJob) -> str:
    video = VideoInfo.objects.filter(url=job.url).first()
    if not video:
        return ""
    live_hls_formats = (video.raw_metadata or {}).get("live_hls_formats") or []
    selected = _select_live_hls_format(live_hls_formats, job.selected_quality)
    return selected.get("url") or selected.get("manifest_url") or ""


def _refresh_live_hls_playlist_url(job: DownloadJob) -> str:
    video = analyze_video(job.url)
    live_hls_formats = (video.raw_metadata or {}).get("live_hls_formats") or []
    selected = _select_live_hls_format(live_hls_formats, job.selected_quality)
    return selected.get("url") or selected.get("manifest_url") or ""


def _select_live_hls_format(formats: list[dict], quality: str) -> dict:
    if not formats:
        return {}
    sorted_formats = sorted(formats, key=lambda item: int(item.get("height") or 0))
    if quality == BEST_QUALITY:
        return sorted_formats[-1]
    height = int(quality)
    below_or_equal = [fmt for fmt in sorted_formats if int(fmt.get("height") or 0) <= height]
    return below_or_equal[-1] if below_or_equal else sorted_formats[0]


def parse_hls_playlist(playlist_text: str, playlist_url: str) -> tuple[list[HlsSegment], bool]:
    media_sequence = 0
    next_duration = None
    segment_index = 0
    segments = []
    endlist_seen = False

    for raw_line in playlist_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                media_sequence = int(line.split(":", 1)[1])
            except ValueError:
                media_sequence = 0
        elif line.startswith("#EXTINF:"):
            try:
                next_duration = float(line.split(":", 1)[1].split(",", 1)[0])
            except ValueError:
                next_duration = 0.0
        elif line == "#EXT-X-ENDLIST":
            endlist_seen = True
        elif not line.startswith("#"):
            duration = next_duration if next_duration is not None else 0.0
            segments.append(
                HlsSegment(
                    sequence=media_sequence + segment_index,
                    url=urljoin(playlist_url, line),
                    duration=duration,
                )
            )
            segment_index += 1
            next_duration = None

    return segments, endlist_seen


def _initial_hls_segments_for_job(job: DownloadJob, segments: list[HlsSegment]) -> list[HlsSegment]:
    if job.live_mode != DownloadJob.LiveMode.REWIND_MINUTES:
        return segments

    target_seconds = int(job.rewind_minutes or 0) * 60
    if target_seconds <= 0:
        return segments

    selected = []
    total = 0.0
    for segment in reversed(segments):
        selected.append(segment)
        total += segment.duration
        if total >= target_seconds:
            break
    return list(reversed(selected))


def _download_hls_segments(
    segments: list[HlsSegment],
    segment_dir: Path,
    stop_event: threading.Event,
) -> list[tuple[HlsSegment, Path]]:
    completed = []
    max_workers = max(1, int(settings.LIVE_CONCURRENT_FRAGMENTS))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(_download_hls_segment, segment, segment_dir): segment
            for segment in segments
            if not stop_event.is_set()
        }
        for future in as_completed(futures):
            if stop_event.is_set():
                break
            segment = futures[future]
            completed.append((segment, future.result()))
    return completed


def _download_hls_segment(segment: HlsSegment, segment_dir: Path) -> Path:
    target = segment_dir / f"{segment.sequence:012d}.ts"
    if target.is_file() and target.stat().st_size > 0:
        return target

    request = Request(segment.url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urlopen(request, timeout=20) as response:
            data = response.read()
    except OSError as exc:
        raise DownloadError(f"라이브 조각 다운로드에 실패했습니다: {exc}") from exc

    if not data:
        raise DownloadError("빈 라이브 조각을 받았습니다.")
    target.write_bytes(data)
    return target


def _fetch_text(url: str) -> str:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urlopen(request, timeout=20) as response:
            return response.read().decode("utf-8", errors="replace")
    except OSError as exc:
        raise DownloadError(f"라이브 재생목록을 가져오지 못했습니다: {exc}") from exc


def _merge_hls_segments(segment_paths: list[Path], output_path: Path) -> None:
    concat_path = output_path.with_suffix(".concat.txt")
    concat_path.write_text(
        "".join(f"file '{_ffmpeg_concat_quote(path)}'\n" for path in segment_paths),
        encoding="utf-8",
    )
    command = [
        "ffmpeg",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_path),
        "-c",
        "copy",
        str(output_path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise DownloadError(result.stderr.strip() or "라이브 조각 병합에 실패했습니다.")


def _ffmpeg_concat_quote(path: Path) -> str:
    return str(path).replace("'", "'\\''")


def _run_live_job(job_id: int) -> None:
    job = DownloadJob.objects.get(pk=job_id)
    _update_job(job_id, status=DownloadJob.Status.RUNNING, progress=5, error="", live_recorded_seconds=None)
    command = build_live_ytdlp_command(job)
    log_path = Path(settings.DOWNLOADS_ROOT) / f"{job.id}-live.log"
    monitor_stop = threading.Event()
    monitor_thread = threading.Thread(
        target=_monitor_live_recording_duration,
        args=(job_id, monitor_stop),
        name=f"live-duration-monitor-{job_id}",
        daemon=True,
    )

    try:
        with log_path.open("w", encoding="utf-8") as log_file:
            process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=log_file,
                text=True,
                start_new_session=os.name != "nt",
            )
            with _live_processes_lock:
                _live_processes[job_id] = process
            monitor_thread.start()
            return_code = process.wait()

        monitor_stop.set()
        monitor_thread.join(timeout=2)
        with _live_processes_lock:
            _live_processes.pop(job_id, None)

        job.refresh_from_db()
        if job.status == DownloadJob.Status.STOPPING:
            _update_job(job_id, status=DownloadJob.Status.POSTPROCESSING, progress=96)
            _finalize_downloaded_file(job_id, DownloadJob.Status.STOPPED)
            return
        if return_code != 0:
            raise DownloadError(_live_error_message(log_path))

        _update_job(job_id, status=DownloadJob.Status.POSTPROCESSING, progress=96)
        _finalize_downloaded_file(job_id, DownloadJob.Status.COMPLETED)
    except Exception as exc:
        monitor_stop.set()
        if monitor_thread.is_alive():
            monitor_thread.join(timeout=2)
        with _live_processes_lock:
            _live_processes.pop(job_id, None)
        DownloadJob.objects.filter(pk=job_id).update(status=DownloadJob.Status.FAILED, error=str(exc))


def _finalize_downloaded_file(job_id: int, final_status: str) -> None:
    job = DownloadJob.objects.get(pk=job_id)
    downloaded_file = _find_final_file(job)
    if not downloaded_file:
        raise DownloadError("완료된 파일을 찾을 수 없습니다.")

    final_file = rename_completed_file(job, downloaded_file, job.title or downloaded_file.stem)
    duration = read_media_duration_seconds(final_file)
    DownloadedFile.objects.update_or_create(
        job_id=job_id,
        defaults={
            "title": job.title or final_file.stem,
            "format": job.format,
            "quality": job.selected_quality,
            "filename": final_file.name,
            "path": str(final_file),
            "size": final_file.stat().st_size,
        },
    )
    update_fields = {"status": final_status, "progress": 100, "error": ""}
    if duration is not None:
        update_fields["live_recorded_seconds"] = duration
    DownloadJob.objects.filter(pk=job_id).update(**update_fields)


def _monitor_live_recording_duration(job_id: int, stop_event: threading.Event) -> None:
    while not stop_event.wait(2):
        job = DownloadJob.objects.filter(pk=job_id).first()
        if not job or job.status not in {DownloadJob.Status.RUNNING, DownloadJob.Status.STOPPING}:
            return
        candidate = _find_live_recording_file(job)
        if not candidate:
            continue
        duration = read_media_duration_seconds(candidate)
        if duration is not None:
            _update_job(job_id, live_recorded_seconds=duration)


def read_media_duration_seconds(path: Path) -> int | None:
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if result.returncode != 0:
        return None
    output = result.stdout.strip()
    if not output or output.upper() == "N/A":
        return None
    try:
        duration = float(output)
    except ValueError:
        return None
    if duration < 0:
        return None
    return int(duration)


def _find_live_recording_file(job: DownloadJob) -> Path | None:
    output_dir = Path(settings.DOWNLOADS_ROOT)
    candidates = [
        candidate
        for candidate in output_dir.glob(f"{job.id}-*")
        if candidate.is_file() and _is_media_candidate(candidate)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: (path.stat().st_size, path.stat().st_mtime))


def _is_media_candidate(path: Path) -> bool:
    name = path.name.lower()
    if name.endswith((".log", ".ytdl", ".json", ".jpg", ".webp")):
        return False
    return name.endswith((".mp4", ".mp4.part", ".ts", ".ts.part", ".m4s", ".m4s.part", ".part"))


def _request_process_stop(process: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            process.terminate()
        else:
            os.killpg(process.pid, signal.SIGINT)
        for _ in range(30):
            if process.poll() is not None:
                return
            time.sleep(0.1)
        process.terminate()
    except ProcessLookupError:
        return


def _live_error_message(log_path: Path) -> str:
    message = ""
    if log_path.is_file():
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        message = "\n".join(lines[-3:]).strip()
    lowered = message.lower()
    if "live" in lowered and any(word in lowered for word in ("start", "fragment", "section", "dvr")):
        return "YouTube가 과거 라이브 구간을 제공하지 않아 해당 구간부터 녹화할 수 없습니다."
    return message or "라이브 녹화에 실패했습니다."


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
        if candidate.is_file() and not candidate.name.endswith((".part", ".ytdl", ".log")):
            return candidate
    return None
