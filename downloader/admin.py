from django.contrib import admin

from .models import DownloadJob, DownloadedFile, VideoInfo


@admin.register(VideoInfo)
class VideoInfoAdmin(admin.ModelAdmin):
    list_display = ("title", "url", "duration", "created_at")
    search_fields = ("title", "url")
    readonly_fields = ("created_at", "updated_at")


@admin.register(DownloadJob)
class DownloadJobAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "job_type", "format", "selected_quality", "status", "progress", "created_at")
    list_filter = ("job_type", "format", "status")
    search_fields = ("title", "url")
    readonly_fields = ("created_at", "updated_at")


@admin.register(DownloadedFile)
class DownloadedFileAdmin(admin.ModelAdmin):
    list_display = ("title", "format", "quality", "filename", "size", "created_at")
    list_filter = ("format",)
    search_fields = ("title", "filename")
    readonly_fields = ("created_at",)
