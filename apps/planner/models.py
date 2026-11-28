from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower

from .timeutils import to_local

color_validator = RegexValidator(r"^#[0-9a-fA-F]{6}$", "Use a hex color like #d92b26.")


class Project(models.Model):
    name = models.CharField(max_length=80)
    color = models.CharField(max_length=7, default="#d92b26", validators=[color_validator])
    is_archived = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order", "name", "id"]
        constraints = [
            models.UniqueConstraint(Lower("name"), name="planner_project_name_unique"),
        ]

    def __str__(self):
        return self.name


class SubProject(models.Model):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="subprojects")
    name = models.CharField(max_length=80)
    is_archived = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order", "name", "id"]
        constraints = [
            models.UniqueConstraint("project", Lower("name"), name="planner_subproject_name_unique"),
        ]

    def __str__(self):
        return f"{self.project} › {self.name}"


class Task(models.Model):
    title = models.CharField(max_length=200)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="tasks")
    subproject = models.ForeignKey(
        SubProject, on_delete=models.PROTECT, related_name="tasks", null=True, blank=True
    )
    assignee = models.CharField(max_length=60, blank=True)
    # Calendar date in the planner time zone. Null means "no date".
    date = models.DateField(null=True, blank=True)
    # Exact start (UTC). Null means all day (or no date).
    starts_at = models.DateTimeField(null=True, blank=True)
    estimate_minutes = models.PositiveIntegerField(
        default=60, validators=[MinValueValidator(5), MaxValueValidator(1440)]
    )
    notes = models.TextField(blank=True)
    is_done = models.BooleanField(default=False)
    done_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [F("date").asc(nulls_last=True), F("starts_at").asc(nulls_first=True), "id"]
        indexes = [models.Index(fields=["date"])]
        constraints = [
            models.CheckConstraint(
                condition=Q(starts_at__isnull=True) | Q(date__isnull=False),
                name="planner_task_start_needs_date",
            ),
        ]

    def __str__(self):
        return self.title

    @property
    def start_time(self):
        return to_local(self.starts_at).time() if self.starts_at else None


class TimeEntry(models.Model):
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="time_entries")
    started_at = models.DateTimeField()
    # Null while the timer runs.
    ended_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-started_at", "-id"]
        verbose_name_plural = "time entries"
        constraints = [
            models.CheckConstraint(
                condition=Q(ended_at__isnull=True) | Q(ended_at__gt=F("started_at")),
                name="planner_entry_ends_after_start",
            ),
            # At most one running timer in the whole planner.
            models.UniqueConstraint(
                models.Value(True),
                condition=Q(ended_at__isnull=True),
                name="planner_one_running_timer",
            ),
        ]

    def __str__(self):
        return f"{self.task} · {self.started_at:%Y-%m-%d %H:%M}"
