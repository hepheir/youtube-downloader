from django.db import models


class VideoInfo(models.Model):
    url = models.URLField(unique=True)
    title = models.CharField(max_length=500, blank=True)
    duration = models.PositiveIntegerField(null=True, blank=True)
    thumbnail = models.URLField(blank=True)
    available_mp4_heights = models.JSONField(default=list, blank=True)
    raw_metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return self.title or self.url


class DownloadJob(models.Model):
    class JobType(models.TextChoices):
        VIDEO = "video", "Video"
        LIVE = "live", "Live"

    class Format(models.TextChoices):
        MP3 = "mp3", "MP3"
        MP4 = "mp4", "MP4"

    class LiveMode(models.TextChoices):
        FROM_NOW = "from_now", "From now"
        WAIT_START = "wait_start", "Wait for start"
        FROM_START = "from_start", "From start"
        REWIND_MINUTES = "rewind_minutes", "Rewind minutes"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        POSTPROCESSING = "postprocessing", "Postprocessing"
        COMPLETED = "completed", "Completed"
        STOPPING = "stopping", "Stopping"
        STOPPED = "stopped", "Stopped"
        FAILED = "failed", "Failed"

    url = models.URLField()
    title = models.CharField(max_length=500, blank=True)
    job_type = models.CharField(max_length=10, choices=JobType.choices, default=JobType.VIDEO)
    format = models.CharField(max_length=10, choices=Format.choices)
    selected_quality = models.CharField(max_length=20)
    live_mode = models.CharField(max_length=20, choices=LiveMode.choices, blank=True)
    rewind_minutes = models.PositiveIntegerField(null=True, blank=True)
    live_recorded_seconds = models.PositiveIntegerField(null=True, blank=True)
    use_fast_catchup = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    progress = models.PositiveSmallIntegerField(default=0)
    error = models.TextField(blank=True)
    stop_requested_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_format_display()} {self.selected_quality} - {self.title or self.url}"


class DownloadedFile(models.Model):
    job = models.OneToOneField(DownloadJob, on_delete=models.CASCADE, related_name="downloaded_file")
    title = models.CharField(max_length=500)
    format = models.CharField(max_length=10, choices=DownloadJob.Format.choices)
    quality = models.CharField(max_length=20)
    filename = models.CharField(max_length=500)
    path = models.CharField(max_length=1000)
    size = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.filename
