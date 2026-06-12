from pathlib import Path

from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from .models import DownloadJob, DownloadedFile, VideoInfo
from .services import (
    BEST_QUALITY,
    DEFAULT_MP3_QUALITY,
    MP3_QUALITIES,
    analyze_video,
    create_job,
    default_mp4_quality,
)


@require_GET
def index(request):
    return render(
        request,
        "downloader/index.html",
        {
            "mp3_qualities": MP3_QUALITIES,
            "default_mp3_quality": DEFAULT_MP3_QUALITY,
            "files": DownloadedFile.objects.select_related("job")[:25],
            "jobs": DownloadJob.objects.exclude(status=DownloadJob.Status.COMPLETED)[:10],
        },
    )


@require_POST
def analyze(request):
    url = request.POST.get("url", "")
    try:
        video = analyze_video(url)
    except Exception as exc:
        return render(request, "downloader/partials/analyze_error.html", {"error": str(exc)}, status=400)

    return render(
        request,
        "downloader/partials/download_options.html",
        {
            "video": video,
            "mp3_qualities": MP3_QUALITIES,
            "default_mp3_quality": DEFAULT_MP3_QUALITY,
            "default_mp4_quality": default_mp4_quality(video.available_mp4_heights),
            "best_quality": BEST_QUALITY,
        },
    )


@require_POST
def create_download_job(request):
    try:
        job = create_job(
            request.POST.get("url", ""),
            request.POST.get("format", ""),
            request.POST.get("quality", ""),
        )
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))

    return render(request, "downloader/partials/job_status.html", {"job": job})


@require_GET
def job_status(request, job_id):
    job = get_object_or_404(DownloadJob.objects.select_related("downloaded_file"), pk=job_id)
    return render(request, "downloader/partials/job_status.html", {"job": job})


@require_GET
def download_file(request, file_id):
    downloaded = get_object_or_404(DownloadedFile, pk=file_id)
    path = Path(downloaded.path)
    if not path.is_file():
        raise Http404("파일을 찾을 수 없습니다.")
    return FileResponse(path.open("rb"), as_attachment=True, filename=downloaded.filename)


@require_POST
def delete_file(request, file_id):
    downloaded = get_object_or_404(DownloadedFile, pk=file_id)
    path = Path(downloaded.path)
    if path.is_file():
        path.unlink()
    downloaded.delete()
    messages.success(request, "파일을 삭제했습니다.")
    return redirect("downloader:index")

