from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from .models import DownloadJob, DownloadedFile, VideoInfo
from .services import (
    BEST_QUALITY,
    DEFAULT_MP3_QUALITY,
    build_display_filename,
    build_ytdlp_options,
    create_job,
    default_mp4_quality,
    extract_mp4_heights,
    quality_label,
    rename_completed_file,
    safe_filename_stem,
    unique_path,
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

    def test_safe_filename_stem_preserves_korean_and_replaces_unsafe_chars(self):
        stem = safe_filename_stem('한글 제목 / test: "clip"*?', "fallback")

        self.assertEqual(stem, "한글 제목 _ test_ _clip")

    def test_safe_filename_stem_uses_fallback_when_empty(self):
        self.assertEqual(safe_filename_stem('////', "video-1"), "video-1")

    def test_quality_label(self):
        self.assertEqual(quality_label(DownloadJob.Format.MP3, "192"), "mp3-192kbps")
        self.assertEqual(quality_label(DownloadJob.Format.MP4, "720"), "mp4-720p")
        self.assertEqual(quality_label(DownloadJob.Format.MP4, BEST_QUALITY), "mp4-best")

    def test_build_display_filename_truncates_to_limit(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            format=DownloadJob.Format.MP3,
            selected_quality="320",
        )

        filename = build_display_filename(job, "가" * 300, ".mp3")

        self.assertLessEqual(len(filename), 180)
        self.assertTrue(filename.endswith(" [mp3-320kbps].mp3"))

    def test_unique_path_adds_suffix_on_collision(self):
        tmp_dir = Path(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        existing = tmp_dir / "Sample [mp4-720p].mp4"
        existing.write_text("x")

        self.assertEqual(unique_path(tmp_dir, existing.name).name, "Sample [mp4-720p] (2).mp4")

    def test_rename_completed_file_uses_safe_display_name(self):
        tmp_dir = Path(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        source = tmp_dir / "1-abc.mp3"
        source.write_text("audio")
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            format=DownloadJob.Format.MP3,
            selected_quality="192",
        )

        target = rename_completed_file(job, source, "한글 제목 / sample")

        self.assertFalse(source.exists())
        self.assertEqual(target.name, "한글 제목 _ sample [mp3-192kbps].mp3")
        self.assertTrue(target.exists())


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
