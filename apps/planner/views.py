from datetime import date

from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.blog.views import DashboardMixin

from . import services
from .models import Project, SubProject, Task, TimeEntry
from .serializers import ProjectSerializer, SubProjectSerializer, TaskSerializer, TimeEntrySerializer
from .timeutils import day_bounds, local_today


def _conflict(detail: str) -> Response:
    return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)


def _parse_date(request, name: str) -> date | None:
    raw = request.query_params.get(name)
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValidationError({name: "Use the format YYYY-MM-DD."})


def _running_task_id():
    entry = TimeEntry.objects.filter(ended_at__isnull=True).values_list("task_id", flat=True).first()
    return entry


def _stats_context() -> dict:
    open_rows = Task.objects.filter(is_done=False).values("project", "subproject").annotate(n=Count("id")).order_by()
    open_project, open_sub = {}, {}
    for row in open_rows:
        open_project[row["project"]] = open_project.get(row["project"], 0) + row["n"]
        if row["subproject"]:
            open_sub[row["subproject"]] = row["n"]
    return {
        "tracked_project": services.tracked_by(["task__project"]),
        "tracked_sub": services.tracked_by(["task__subproject"]),
        "open_project": open_project,
        "open_sub": open_sub,
    }


class ProjectViewSet(DashboardMixin, viewsets.ModelViewSet):
    serializer_class = ProjectSerializer
    queryset = Project.objects.prefetch_related("subprojects")

    def get_serializer_context(self):
        return {**super().get_serializer_context(), **_stats_context()}

    def destroy(self, request, *args, **kwargs):
        project = self.get_object()
        if project.tasks.exists():
            return _conflict("This project has tasks. Archive it instead.")
        project.subprojects.all().delete()
        project.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class SubProjectViewSet(DashboardMixin, viewsets.ModelViewSet):
    serializer_class = SubProjectSerializer
    queryset = SubProject.objects.select_related("project")

    def get_serializer_context(self):
        return {**super().get_serializer_context(), **_stats_context()}

    def destroy(self, request, *args, **kwargs):
        sub = self.get_object()
        if sub.tasks.exists():
            return _conflict("This sub-project has tasks. Archive it instead.")
        sub.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class TaskViewSet(DashboardMixin, viewsets.ModelViewSet):
    serializer_class = TaskSerializer

    def get_queryset(self):
        params = self.request.query_params
        qs = Task.objects.annotate(tracked=services.tracked_seconds_expression(timezone.now()))
        start, end = _parse_date(self.request, "from"), _parse_date(self.request, "to")
        if start:
            qs = qs.filter(date__gte=start)
        if end:
            qs = qs.filter(date__lte=end)
        if params.get("undated") == "1":
            qs = qs.filter(date__isnull=True)
        if params.get("project"):
            qs = qs.filter(project_id__in=[p for p in params["project"].split(",") if p.isdigit()])
        if "assignee" in params:
            qs = qs.filter(assignee__iexact=params["assignee"].strip())
        if params.get("done") in ("0", "1"):
            qs = qs.filter(is_done=params["done"] == "1")
        # Completion date range, as planner-time-zone calendar days (inclusive). Implies done.
        done_from, done_to = _parse_date(self.request, "done_from"), _parse_date(self.request, "done_to")
        if done_from or done_to:
            qs = qs.filter(is_done=True)
        if done_from:
            qs = qs.filter(done_at__gte=day_bounds(done_from)[0])
        if done_to:
            qs = qs.filter(done_at__lt=day_bounds(done_to)[1])
        if params.get("q"):
            q = params["q"].strip()
            qs = qs.filter(Q(title__icontains=q) | Q(notes__icontains=q))
        return qs

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "running_task_id": _running_task_id()}

    @transaction.atomic
    def perform_update(self, serializer):
        task = serializer.save()
        # Completing a task stops its timer.
        if task.is_done:
            services.stop_timer(task)

    def update(self, request, *args, **kwargs):
        response = super().update(request, *args, **kwargs)
        # Refresh tracked time and running state after a possible timer stop.
        task = self.get_queryset().get(pk=kwargs["pk"])
        response.data = self.get_serializer(task).data
        return response

    def destroy(self, request, *args, **kwargs):
        task = self.get_object()
        if task.time_entries.exists():
            return _conflict("This task has tracked time. Mark it done instead, or delete its time entries first.")
        task.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class TimeEntryViewSet(
    DashboardMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = TimeEntrySerializer

    def get_queryset(self):
        qs = TimeEntry.objects.all()
        task = self.request.query_params.get("task")
        if task:
            if not task.isdigit():
                raise ValidationError({"task": "Use a task id."})
            qs = qs.filter(task_id=task)
        return qs


def _timer_payload(request) -> dict:
    entry = services.running_entry()
    running = None
    if entry is not None:
        task = Task.objects.annotate(tracked=services.tracked_seconds_expression(timezone.now())).get(pk=entry.task_id)
        context = {"request": request, "running_task_id": entry.task_id}
        running = {"entry": entry.pk, "started_at": entry.started_at, "task": TaskSerializer(task, context=context).data}
    return {
        "running": running,
        "today": local_today().isoformat(),
        "today_seconds": services.seconds_on_day(),
        "server_time": timezone.now(),
    }


class TimerView(DashboardMixin, APIView):
    def get(self, request):
        return Response(_timer_payload(request))


class TimerStartView(DashboardMixin, APIView):
    def post(self, request):
        task_id = request.data.get("task")
        if not isinstance(task_id, int) and not (isinstance(task_id, str) and task_id.isdigit()):
            raise ValidationError({"task": "Choose a task."})
        task = get_object_or_404(Task, pk=task_id)
        try:
            services.start_timer(task)
        except IntegrityError:
            return _conflict("Another timer was started at the same moment. Try again.")
        return Response(_timer_payload(request))


class TimerStopView(DashboardMixin, APIView):
    def post(self, request):
        services.stop_timer()
        return Response(_timer_payload(request))


class AssigneeListView(DashboardMixin, APIView):
    """Past assignee tags for suggestions. Spellings that differ only in case become one:
    the most used spelling wins, then the most recent."""

    def get(self, request):
        rows = (
            Task.objects.exclude(assignee="")
            .values("assignee")
            .annotate(n=Count("id"), last=Max("updated_at"))
            .order_by()
        )
        best = {}
        for row in rows:
            key = row["assignee"].lower()
            if key not in best or (row["n"], row["last"]) > (best[key]["n"], best[key]["last"]):
                best[key] = row
        return Response(sorted((row["assignee"] for row in best.values()), key=str.lower))
