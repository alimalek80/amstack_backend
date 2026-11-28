from django.urls import include, path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("projects", views.ProjectViewSet, basename="planner-project")
router.register("subprojects", views.SubProjectViewSet, basename="planner-subproject")
router.register("tasks", views.TaskViewSet, basename="planner-task")
router.register("time-entries", views.TimeEntryViewSet, basename="planner-time-entry")

# Mounted at /api/dashboard/planner/ (superusers only).
urlpatterns = [
    path("timer/", views.TimerView.as_view(), name="planner-timer"),
    path("timer/start/", views.TimerStartView.as_view(), name="planner-timer-start"),
    path("timer/stop/", views.TimerStopView.as_view(), name="planner-timer-stop"),
    path("assignees/", views.AssigneeListView.as_view(), name="planner-assignees"),
    path("", include(router.urls)),
]
