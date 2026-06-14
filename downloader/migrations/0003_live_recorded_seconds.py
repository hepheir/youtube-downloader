from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("downloader", "0002_live_recording"),
    ]

    operations = [
        migrations.AddField(
            model_name="downloadjob",
            name="live_recorded_seconds",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
