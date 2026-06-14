from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("downloader", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="downloadjob",
            name="job_type",
            field=models.CharField(choices=[("video", "Video"), ("live", "Live")], default="video", max_length=10),
        ),
        migrations.AddField(
            model_name="downloadjob",
            name="live_mode",
            field=models.CharField(
                blank=True,
                choices=[
                    ("from_now", "From now"),
                    ("wait_start", "Wait for start"),
                    ("from_start", "From start"),
                    ("rewind_minutes", "Rewind minutes"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="downloadjob",
            name="rewind_minutes",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="downloadjob",
            name="stop_requested_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="downloadjob",
            name="status",
            field=models.CharField(
                choices=[
                    ("queued", "Queued"),
                    ("running", "Running"),
                    ("postprocessing", "Postprocessing"),
                    ("completed", "Completed"),
                    ("stopping", "Stopping"),
                    ("stopped", "Stopped"),
                    ("failed", "Failed"),
                ],
                default="queued",
                max_length=20,
            ),
        ),
    ]
