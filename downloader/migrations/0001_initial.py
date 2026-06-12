from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="DownloadJob",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("url", models.URLField()),
                ("title", models.CharField(blank=True, max_length=500)),
                ("format", models.CharField(choices=[("mp3", "MP3"), ("mp4", "MP4")], max_length=10)),
                ("selected_quality", models.CharField(max_length=20)),
                ("status", models.CharField(choices=[("queued", "Queued"), ("running", "Running"), ("postprocessing", "Postprocessing"), ("completed", "Completed"), ("failed", "Failed")], default="queued", max_length=20)),
                ("progress", models.PositiveSmallIntegerField(default=0)),
                ("error", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="VideoInfo",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("url", models.URLField(unique=True)),
                ("title", models.CharField(blank=True, max_length=500)),
                ("duration", models.PositiveIntegerField(blank=True, null=True)),
                ("thumbnail", models.URLField(blank=True)),
                ("available_mp4_heights", models.JSONField(blank=True, default=list)),
                ("raw_metadata", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"ordering": ["-updated_at"]},
        ),
        migrations.CreateModel(
            name="DownloadedFile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField(max_length=500)),
                ("format", models.CharField(choices=[("mp3", "MP3"), ("mp4", "MP4")], max_length=10)),
                ("quality", models.CharField(max_length=20)),
                ("filename", models.CharField(max_length=500)),
                ("path", models.CharField(max_length=1000)),
                ("size", models.PositiveBigIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("job", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="downloaded_file", to="downloader.downloadjob")),
            ],
            options={"ordering": ["-created_at"]},
        ),
    ]

