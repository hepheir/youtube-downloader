from django.core.management.base import BaseCommand

from downloader.services import recover_interrupted_jobs


class Command(BaseCommand):
    help = "Mark queued/running/postprocessing download jobs as failed after a server restart."

    def handle(self, *args, **options):
        recover_interrupted_jobs()
        self.stdout.write(self.style.SUCCESS("Interrupted download jobs recovered."))

