import os
import sys
from django.apps import AppConfig


class DownloaderConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "downloader"

    def ready(self):
        if os.environ.get("DISABLE_DOWNLOAD_WORKER") == "1":
            return
        command = sys.argv[0:2]
        should_start = any(token in " ".join(command) for token in ("runserver", "gunicorn", "uwsgi"))
        if not should_start:
            return

        from .services import start_worker

        start_worker()
