from pathlib import Path
import subprocess
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from .models import DownloadJob, DownloadedFile, VideoInfo
from .services import (
    BEST_QUALITY,
    DEFAULT_MP3_QUALITY,
    _find_live_recording_file,
    _initial_hls_segments_for_job,
    _merge_hls_segments,
    build_live_ytdlp_command,
    build_display_filename,
    build_ytdlp_options,
    create_job,
    default_mp4_quality,
    extract_mp4_heights,
    extract_live_hls_formats,
    is_active_live,
    is_upcoming_live,
    parse_hls_playlist,
    quality_label,
    rename_completed_file,
    read_media_duration_seconds,
    safe_filename_stem,
    stop_live_job,
    unique_path,
    validate_public_url,
    HlsSegment,
)
from .templatetags.duration_filters import duration_label


@override_settings(DISABLE_DOWNLOAD_WORKER=True)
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

    def test_extract_live_hls_formats_detects_dvr_formats(self):
        info = {
            "formats": [
                {
                    "format_id": "300",
                    "protocol": "m3u8_native",
                    "height": 720,
                    "url": "https://example.com/playlist/index.m3u8?playlist_type/DVR",
                    "manifest_url": "",
                },
                {
                    "format_id": "18",
                    "protocol": "https",
                    "height": 360,
                    "url": "https://example.com/video.mp4",
                },
            ]
        }

        formats = extract_live_hls_formats(info)

        self.assertEqual(formats[0]["format_id"], "300")
        self.assertEqual(formats[0]["height"], 720)

    def test_default_mp4_quality_prefers_720_or_best_available_below(self):
        self.assertEqual(default_mp4_quality([360, 720, 1080]), "720")
        self.assertEqual(default_mp4_quality([360, 480, 1080]), "480")
        self.assertEqual(default_mp4_quality([1080, 2160]), "1080")
        self.assertEqual(default_mp4_quality([]), BEST_QUALITY)

    def test_create_job_normalizes_mp3_quality(self):
        job = create_job("https://example.com/watch?v=1", DownloadJob.Format.MP3, "999")

        self.assertEqual(job.selected_quality, DEFAULT_MP3_QUALITY)
        self.assertEqual(job.status, DownloadJob.Status.QUEUED)
        self.assertEqual(job.job_type, DownloadJob.JobType.VIDEO)

    def test_create_live_job_rejects_mp3(self):
        with self.assertRaisesMessage(ValueError, "라이브 스트리밍은 MP4 녹화만 지원합니다."):
            create_job(
                "https://example.com/watch?v=1",
                DownloadJob.Format.MP3,
                "192",
                job_type=DownloadJob.JobType.LIVE,
                live_mode=DownloadJob.LiveMode.FROM_NOW,
            )

    def test_create_live_job_requires_positive_rewind_minutes(self):
        with self.assertRaisesMessage(ValueError, "1분 이상"):
            create_job(
                "https://example.com/watch?v=1",
                DownloadJob.Format.MP4,
                "720",
                job_type=DownloadJob.JobType.LIVE,
                live_mode=DownloadJob.LiveMode.REWIND_MINUTES,
                rewind_minutes="0",
            )

    def test_create_live_job_stores_fast_catchup_when_dvr_supported(self):
        VideoInfo.objects.create(
            url="https://example.com/watch?v=1",
            title="Live",
            raw_metadata={"supports_live_dvr": True},
        )

        job = create_job(
            "https://example.com/watch?v=1",
            DownloadJob.Format.MP4,
            "720",
            job_type=DownloadJob.JobType.LIVE,
            live_mode=DownloadJob.LiveMode.FROM_START,
            use_fast_catchup=True,
        )

        self.assertTrue(job.use_fast_catchup)

    def test_create_live_job_forces_fast_catchup_off_without_dvr(self):
        VideoInfo.objects.create(
            url="https://example.com/watch?v=1",
            title="Live",
            raw_metadata={"supports_live_dvr": False},
        )

        job = create_job(
            "https://example.com/watch?v=1",
            DownloadJob.Format.MP4,
            "720",
            job_type=DownloadJob.JobType.LIVE,
            live_mode=DownloadJob.LiveMode.FROM_START,
            use_fast_catchup=True,
        )

        self.assertFalse(job.use_fast_catchup)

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

    def test_build_live_ytdlp_command_for_waiting_live(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            job_type=DownloadJob.JobType.LIVE,
            format=DownloadJob.Format.MP4,
            selected_quality="720",
            live_mode=DownloadJob.LiveMode.WAIT_START,
        )

        command = build_live_ytdlp_command(job)

        self.assertIn("--wait-for-video", command)
        self.assertIn("30-60", command)
        self.assertIn("--hls-use-mpegts", command)
        self.assertIn("height<=720", " ".join(command))

    def test_build_live_ytdlp_command_for_from_start_uses_native_concurrent_fragments(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            job_type=DownloadJob.JobType.LIVE,
            format=DownloadJob.Format.MP4,
            selected_quality="720",
            live_mode=DownloadJob.LiveMode.FROM_START,
        )

        command = build_live_ytdlp_command(job)

        self.assertIn("--live-from-start", command)
        self.assertIn("--hls-prefer-native", command)
        self.assertIn("--concurrent-fragments", command)
        self.assertIn("8", command)

    @override_settings(LIVE_CONCURRENT_FRAGMENTS=4)
    def test_build_live_ytdlp_command_for_from_start_uses_configured_fragment_count(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            job_type=DownloadJob.JobType.LIVE,
            format=DownloadJob.Format.MP4,
            selected_quality="720",
            live_mode=DownloadJob.LiveMode.FROM_START,
        )

        command = build_live_ytdlp_command(job)
        fragment_flag_index = command.index("--concurrent-fragments")

        self.assertEqual(command[fragment_flag_index + 1], "4")

    def test_build_live_ytdlp_command_for_rewind_minutes(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            job_type=DownloadJob.JobType.LIVE,
            format=DownloadJob.Format.MP4,
            selected_quality="best",
            live_mode=DownloadJob.LiveMode.REWIND_MINUTES,
            rewind_minutes=10,
        )

        command = build_live_ytdlp_command(job)

        self.assertIn("--download-sections", command)
        self.assertIn("*-600-999999", command)
        self.assertNotIn("--hls-prefer-native", command)
        self.assertNotIn("--concurrent-fragments", command)

    def test_parse_hls_playlist_reads_segments_and_endlist(self):
        playlist = "\n".join(
            [
                "#EXTM3U",
                "#EXT-X-MEDIA-SEQUENCE:42",
                "#EXTINF:6.0,",
                "seg42.ts",
                "#EXTINF:5.5,",
                "https://cdn.example.com/seg43.ts",
                "#EXT-X-ENDLIST",
            ]
        )

        segments, endlist_seen = parse_hls_playlist(playlist, "https://example.com/live/index.m3u8")

        self.assertTrue(endlist_seen)
        self.assertEqual([segment.sequence for segment in segments], [42, 43])
        self.assertEqual(segments[0].duration, 6.0)
        self.assertEqual(segments[0].url, "https://example.com/live/seg42.ts")

    def test_initial_hls_segments_for_rewind_selects_recent_minutes(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            job_type=DownloadJob.JobType.LIVE,
            format=DownloadJob.Format.MP4,
            selected_quality="720",
            live_mode=DownloadJob.LiveMode.REWIND_MINUTES,
            rewind_minutes=1,
        )
        segments = [HlsSegment(index, f"https://example.com/{index}.ts", 30.0) for index in range(4)]

        selected = _initial_hls_segments_for_job(job, segments)

        self.assertEqual([segment.sequence for segment in selected], [2, 3])

    def test_merge_hls_segments_invokes_ffmpeg_concat(self):
        tmp_dir = Path(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        segments = [tmp_dir / "1.ts", tmp_dir / "2.ts"]
        for segment in segments:
            segment.write_text("segment")
        output = tmp_dir / "out.mp4"
        completed = subprocess.CompletedProcess(args=["ffmpeg"], returncode=0, stdout="", stderr="")

        with patch("downloader.services.subprocess.run", return_value=completed) as run:
            _merge_hls_segments(segments, output)

        command = run.call_args.args[0]
        self.assertIn("ffmpeg", command)
        self.assertIn(str(output), command)

    def test_live_status_helpers_read_metadata(self):
        active = VideoInfo(raw_metadata={"is_live": True, "live_status": "is_live"})
        upcoming = VideoInfo(raw_metadata={"live_status": "is_upcoming"})

        self.assertTrue(is_active_live(active))
        self.assertTrue(is_upcoming_live(upcoming))

    def test_stop_live_job_marks_running_job_stopping(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            job_type=DownloadJob.JobType.LIVE,
            format=DownloadJob.Format.MP4,
            selected_quality="720",
            live_mode=DownloadJob.LiveMode.FROM_NOW,
            status=DownloadJob.Status.RUNNING,
        )

        stopped = stop_live_job(job.id)

        self.assertEqual(stopped.status, DownloadJob.Status.STOPPING)
        self.assertIsNotNone(stopped.stop_requested_at)

    def test_duration_label_formats_minutes_and_hours(self):
        self.assertEqual(duration_label(65), "01:05")
        self.assertEqual(duration_label(3661), "01:01:01")
        self.assertEqual(duration_label(None), "")

    def test_read_media_duration_seconds_returns_none_on_ffprobe_failure(self):
        result = subprocess.CompletedProcess(args=["ffprobe"], returncode=1, stdout="", stderr="error")
        with patch("downloader.services.subprocess.run", return_value=result):
            duration = read_media_duration_seconds(Path("/tmp/missing.mp4"))

        self.assertIsNone(duration)

    def test_read_media_duration_seconds_parses_ffprobe_output(self):
        result = subprocess.CompletedProcess(args=["ffprobe"], returncode=0, stdout="123.646244\n", stderr="")
        with patch("downloader.services.subprocess.run", return_value=result):
            duration = read_media_duration_seconds(Path("/tmp/sample.mp4"))

        self.assertEqual(duration, 123)

    def test_find_live_recording_file_ignores_logs(self):
        tmp_dir = Path(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        self.enterContext(override_settings(DOWNLOADS_ROOT=tmp_dir))
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            job_type=DownloadJob.JobType.LIVE,
            format=DownloadJob.Format.MP4,
            selected_quality="720",
        )
        (tmp_dir / f"{job.id}-live.log").write_text("log")
        media = tmp_dir / f"{job.id}-abc.mp4.part"
        media.write_text("media")

        self.assertEqual(_find_live_recording_file(job), media)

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

    def test_analyze_renders_active_live_recording_options(self):
        video = VideoInfo(
            url="https://example.com/watch?v=1",
            title="Live Sample",
            available_mp4_heights=[720, 1080],
            raw_metadata={"is_live": True, "live_status": "is_live"},
        )
        with patch("downloader.views.analyze_video", return_value=video):
            response = self.client.post(reverse("downloader:analyze"), {"url": video.url})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "라이브 녹화 시작")
        self.assertContains(response, "현재부터")
        self.assertContains(response, "몇 분 전부터")
        self.assertContains(response, 'id="rewind-minutes-field" hidden')
        self.assertNotContains(response, "192 kbps")

    def test_analyze_renders_fast_catchup_checkbox_for_dvr_live(self):
        video = VideoInfo(
            url="https://example.com/watch?v=1",
            title="Live Sample",
            available_mp4_heights=[720],
            raw_metadata={"is_live": True, "live_status": "is_live", "supports_live_dvr": True},
        )
        with patch("downloader.views.analyze_video", return_value=video):
            response = self.client.post(reverse("downloader:analyze"), {"url": video.url})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "빠른 따라잡기 사용")
        self.assertContains(response, 'name="use_fast_catchup" value="1" checked')

    def test_analyze_hides_fast_catchup_checkbox_without_dvr(self):
        video = VideoInfo(
            url="https://example.com/watch?v=1",
            title="Live Sample",
            available_mp4_heights=[720],
            raw_metadata={"is_live": True, "live_status": "is_live", "supports_live_dvr": False},
        )
        with patch("downloader.views.analyze_video", return_value=video):
            response = self.client.post(reverse("downloader:analyze"), {"url": video.url})

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "빠른 따라잡기 사용")

    def test_css_hides_hidden_inline_inputs(self):
        css = Path("static/css/app.css").read_text()

        self.assertIn(".inline-input[hidden]", css)
        self.assertIn(".choice[hidden]", css)
        self.assertIn("display: none", css)

    def test_analyze_renders_upcoming_live_wait_option(self):
        video = VideoInfo(
            url="https://example.com/watch?v=1",
            title="Upcoming Live",
            available_mp4_heights=[720],
            raw_metadata={"live_status": "is_upcoming"},
        )
        with patch("downloader.views.analyze_video", return_value=video):
            response = self.client.post(reverse("downloader:analyze"), {"url": video.url})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "시작할 때까지 대기")
        self.assertNotContains(response, "현재부터")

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

    def test_job_status_fragment_renders_live_stop_button(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            title="Live Sample",
            job_type=DownloadJob.JobType.LIVE,
            format=DownloadJob.Format.MP4,
            selected_quality="720",
            live_mode=DownloadJob.LiveMode.FROM_NOW,
            status=DownloadJob.Status.RUNNING,
            progress=5,
        )

        response = self.client.get(reverse("downloader:job_status", args=[job.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "여기까지만 저장")

    def test_job_status_fragment_renders_live_recorded_duration(self):
        job = DownloadJob.objects.create(
            url="https://example.com/watch?v=1",
            title="Live Sample",
            job_type=DownloadJob.JobType.LIVE,
            format=DownloadJob.Format.MP4,
            selected_quality="720",
            live_mode=DownloadJob.LiveMode.FROM_NOW,
            status=DownloadJob.Status.RUNNING,
            progress=5,
            live_recorded_seconds=65,
        )

        response = self.client.get(reverse("downloader:job_status", args=[job.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "녹화 길이 01:05")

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
