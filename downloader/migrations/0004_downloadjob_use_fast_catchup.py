from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("downloader", "0003_live_recorded_seconds"),
    ]

    operations = [
        migrations.AddField(
            model_name="downloadjob",
            name="use_fast_catchup",
            field=models.BooleanField(default=False),
        ),
    ]
