from django.contrib import admin

from .models import Project, SubProject, Task, TimeEntry


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "color", "is_archived", "order")
    list_filter = ("is_archived",)


@admin.register(SubProject)
class SubProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "project", "is_archived", "order")
    list_filter = ("is_archived", "project")


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("title", "project", "subproject", "assignee", "date", "starts_at", "is_done")
    list_filter = ("is_done", "project")
    search_fields = ("title", "notes", "assignee")


@admin.register(TimeEntry)
class TimeEntryAdmin(admin.ModelAdmin):
    list_display = ("task", "started_at", "ended_at")
    list_select_related = ("task",)
