from django.urls import path

from . import views


app_name = "downloader"

urlpatterns = [
    path("", views.index, name="index"),
    path("videos/analyze/", views.analyze, name="analyze"),
    path("jobs/", views.create_download_job, name="create_job"),
    path("jobs/<int:job_id>/status/", views.job_status, name="job_status"),
    path("jobs/<int:job_id>/stop/", views.stop_job, name="stop_job"),
    path("files/<int:file_id>/download/", views.download_file, name="download_file"),
    path("files/<int:file_id>/delete/", views.delete_file, name="delete_file"),
]
