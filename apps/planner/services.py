"""Timer rules and time totals for the planner."""

from datetime import date, timedelta

from django.db import transaction
from django.db.models import DurationField, ExpressionWrapper, F, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import Task, TimeEntry
from .timeutils import day_bounds, local_today, overlap_seconds


def _close(entry: TimeEntry, now) -> None:
    # A timer stopped in the same instant it started has no length; drop it.
    if now <= entry.started_at:
        entry.delete()
        return
    entry.ended_at = now
    entry.save(update_fields=["ended_at"])


@transaction.atomic
def stop_timer(task: Task | None = None) -> TimeEntry | None:
    """Stop the running timer (only if it belongs to `task`, when given). Returns the stopped entry."""
    running = TimeEntry.objects.select_for_update().filter(ended_at__isnull=True)
    if task is not None:
        running = running.filter(task=task)
    entry = running.first()
    if entry is not None:
        _close(entry, timezone.now())
    return entry


@transaction.atomic
def start_timer(task: Task) -> TimeEntry:
    """Start a timer on `task`, stopping any other running timer first. Re-opens a done task."""
    now = timezone.now()
    current = TimeEntry.objects.select_for_update().filter(ended_at__isnull=True).first()
    if current is not None:
        if current.task_id == task.pk:
            return current
        _close(current, now)
    if task.is_done:
        task.is_done = False
        task.done_at = None
        task.save(update_fields=["is_done", "done_at", "updated_at"])
    # A concurrent start that slipped past the lock hits the unique index (IntegrityError).
    return TimeEntry.objects.create(task=task, started_at=now)


def running_entry() -> TimeEntry | None:
    return TimeEntry.objects.filter(ended_at__isnull=True).select_related("task").first()


def entry_duration(now):
    """Length of a time entry; a running entry counts up to `now`."""
    return ExpressionWrapper(
        Coalesce(F("ended_at"), Value(now)) - F("started_at"), output_field=DurationField()
    )


def tracked_by(field_names: list[str], now=None) -> dict:
    """Total tracked seconds grouped by task fields, e.g. ["task__project"]."""
    now = now or timezone.now()
    rows = (
        TimeEntry.objects.values(*field_names)
        .annotate(total=Sum(entry_duration(now)))
        .order_by()
    )
    result = {}
    for row in rows:
        key = tuple(row[name] for name in field_names)
        result[key[0] if len(key) == 1 else key] = int(row["total"].total_seconds()) if row["total"] else 0
    return result


def seconds_on_day(day: date | None = None, now=None) -> int:
    """Tracked seconds inside one planner calendar day; entries crossing midnight are split."""
    now = now or timezone.now()
    day = day or local_today(now)
    lo, hi = day_bounds(day)
    entries = TimeEntry.objects.filter(started_at__lt=hi).exclude(ended_at__lte=lo)
    return sum(overlap_seconds(e.started_at, e.ended_at or now, lo, hi) for e in entries)


def tracked_seconds_expression(now):
    """Annotation for a Task queryset: total tracked seconds as a duration."""
    return Coalesce(
        Sum(
            ExpressionWrapper(
                Coalesce(F("time_entries__ended_at"), Value(now)) - F("time_entries__started_at"),
                output_field=DurationField(),
            )
        ),
        Value(timedelta(0)),
        output_field=DurationField(),
    )
