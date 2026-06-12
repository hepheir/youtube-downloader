from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from .models import DownloadJob, DownloadedFile, VideoInfo
from .services import (
    BEST_QUALITY,
    DEFAULT_MP3_QUALITY,
    build_ytdlp_options,
    create_job,
    default_mp4_quality,
    extract_mp4_heights,
    validate_public_url,
)


class ServiceTests(TestCase):
    def test_validate_public_url_rejects_non_http_urls(self):
        with self.assertRaises(ValueError):
            validate_public_url("file:///etc/passwd")

    def test_extract_mp4_heights_dedupes_and_sorts_video_formats(self):
        info = {
            "formats": [
                {"height": 1080, "vcodec": "avc1"},
                {"height": 720, "vcodec": "vp9"},
                {"height": 720, "vcodec": "avc1"},
                {"height": None, "vcodec": "none"},
                {"height": 144, "vcodec": "none"},
            ]
        }

        self.assertEqual(extract_mp4_heights(info), [720, 1080])

    def test_default_mp4_quality_prefers_720_or_best_available_below(self):
        self.assertEqual(default_mp4_quality([360, 720, 1080]), "720")
        self.assertEqual(default_mp4_quality([360, 480, 1080]), "480")
        self.assertEqual(default_mp4_quality([1080, 2160]), "1080")
        self.assertEqual(default_mp4_quality([]), BEST_QUALITY)

    def test_create_job_normalizes_mp3_quality(self):
        job = create_job("https://example.com/watch?v=1", DownloadJob.Format.MP3, "999")

        self.assertEqual(job.selected_quality, DEFAULT_MP3_QUALITY)
        self.assertEqual(job.status, DownloadJob.Status.QUEUED)

    def test_build_mp3_ytdlp_options(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            format=DownloadJob.Format.MP3,
            selected_quality="320",
        )

        opts = build_ytdlp_options(job)

        self.assertEqual(opts["format"], "bestaudio/best")
        self.assertEqual(opts["postprocessors"][0]["preferredcodec"], "mp3")
        self.assertEqual(opts["postprocessors"][0]["preferredquality"], "320")

    def test_build_mp4_ytdlp_options_for_height(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            format=DownloadJob.Format.MP4,
            selected_quality="720",
        )

        opts = build_ytdlp_options(job)

        self.assertIn("height<=720", opts["format"])
        self.assertEqual(opts["merge_output_format"], "mp4")


@override_settings(DISABLE_DOWNLOAD_WORKER=True)
class ViewTests(TestCase):
    def test_index_renders(self):
        response = self.client.get(reverse("downloader:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "YouTube Downloader")

    def test_analyze_renders_download_options(self):
        video = VideoInfo(
            url="https://example.com/watch?v=1",
            title="Sample",
            available_mp4_heights=[360, 720],
        )
        with patch("downloader.views.analyze_video", return_value=video):
            response = self.client.post(reverse("downloader:analyze"), {"url": video.url})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "720p")
        self.assertContains(response, "192 kbps")

    def test_job_status_fragment_renders_completed_download_link(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            title="Sample",
            format=DownloadJob.Format.MP3,
            selected_quality="192",
            status=DownloadJob.Status.COMPLETED,
            progress=100,
        )
        DownloadedFile.objects.create(
            job=job,
            title="Sample",
            format=DownloadJob.Format.MP3,
            quality="192",
            filename="sample.mp3",
            path="/tmp/sample.mp3",
            size=10,
        )

        response = self.client.get(reverse("downloader:job_status", args=[job.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "파일 다운로드")

    def test_download_file_404s_when_missing_on_disk(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            format=DownloadJob.Format.MP3,
            selected_quality="192",
        )
        downloaded = DownloadedFile.objects.create(
            job=job,
            title="Sample",
            format=DownloadJob.Format.MP3,
            quality="192",
            filename="missing.mp3",
            path="/tmp/does-not-exist.mp3",
            size=10,
        )

        response = self.client.get(reverse("downloader:download_file", args=[downloaded.id]))

        self.assertEqual(response.status_code, 404)

