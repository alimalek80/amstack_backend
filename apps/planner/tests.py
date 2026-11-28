from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import resolve
from django.utils import timezone

from . import services
from .models import Project, SubProject, Task, TimeEntry
from .timeutils import day_bounds, local_to_utc, local_today

User = get_user_model()
BASE = "/api/dashboard/planner/"
UTC = dt_timezone.utc


def utc(*args):
    return datetime(*args, tzinfo=UTC)


class PlannerTestCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email="admin@example.com", password="pass-12345")
        User.objects.create_user(email="staff@example.com", password="pass-12345", is_staff=True)
        self.project = Project.objects.create(name="Amstack", color="#d92b26")
        self.sub = SubProject.objects.create(project=self.project, name="Dashboard")
        self.task = Task.objects.create(title="Build planner", project=self.project, subproject=self.sub)
        self.client.force_login(self.admin)

    def post(self, path, data=None):
        return self.client.post(BASE + path, data or {}, content_type="application/json")

    def patch(self, path, data):
        return self.client.patch(BASE + path, data, content_type="application/json")


class PermissionTests(PlannerTestCase):
    def endpoints(self):
        entry = TimeEntry.objects.create(task=self.task, started_at=utc(2026, 1, 1, 8), ended_at=utc(2026, 1, 1, 9))
        return [
            ("get", "projects/"),
            ("post", "projects/"),
            ("get", f"projects/{self.project.pk}/"),
            ("patch", f"projects/{self.project.pk}/"),
            ("delete", f"projects/{self.project.pk}/"),
            ("get", "subprojects/"),
            ("post", "subprojects/"),
            ("get", "tasks/"),
            ("post", "tasks/"),
            ("patch", f"tasks/{self.task.pk}/"),
            ("delete", f"tasks/{self.task.pk}/"),
            ("get", f"time-entries/?task={self.task.pk}"),
            ("patch", f"time-entries/{entry.pk}/"),
            ("delete", f"time-entries/{entry.pk}/"),
            ("get", "timer/"),
            ("post", "timer/start/"),
            ("post", "timer/stop/"),
            ("get", "assignees/"),
        ]

    def call(self, client, method, path):
        kwargs = {"content_type": "application/json"} if method != "get" else {}
        return getattr(client, method)(BASE + path, **kwargs)

    def test_anonymous_and_staff_are_refused_everywhere(self):
        anon = Client()
        staff = Client()
        staff.login(email="staff@example.com", password="pass-12345")
        for method, path in self.endpoints():
            for client in (anon, staff):
                with self.subTest(method=method, path=path):
                    self.assertEqual(self.call(client, method, path).status_code, 403)
        self.assertTrue(Project.objects.filter(pk=self.project.pk).exists())
        self.assertTrue(Task.objects.filter(pk=self.task.pk).exists())

    def test_writes_need_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        response = client.post(BASE + "projects/", {"name": "Jovira"}, content_type="application/json")
        self.assertEqual(response.status_code, 403)
        client.get("/api/dashboard/auth/me/")
        token = client.cookies["csrftoken"].value
        response = client.post(
            BASE + "projects/", {"name": "Jovira"}, content_type="application/json", HTTP_X_CSRFTOKEN=token
        )
        self.assertEqual(response.status_code, 201)

    def test_planner_lives_only_under_dashboard_api(self):
        self.assertEqual(resolve(BASE + "tasks/").url_name, "planner-task-list")
        for path in ("/api/planner/tasks/", "/api/tasks/", "/api/projects/planner/"):
            response = Client().get(path)
            self.assertNotIn(b"Build planner", response.content)


class ProjectTests(PlannerTestCase):
    def test_list_has_subprojects_and_totals(self):
        TimeEntry.objects.create(task=self.task, started_at=utc(2026, 1, 1, 8), ended_at=utc(2026, 1, 1, 9, 30))
        other = Task.objects.create(title="No sub", project=self.project)
        TimeEntry.objects.create(task=other, started_at=utc(2026, 1, 2, 8), ended_at=utc(2026, 1, 2, 8, 30))
        row = self.client.get(BASE + "projects/").json()[0]
        self.assertEqual(row["name"], "Amstack")
        self.assertEqual(row["tracked_seconds"], 2 * 3600)
        self.assertEqual(row["open_tasks"], 2)
        self.assertEqual(row["subprojects"][0]["tracked_seconds"], 90 * 60)
        self.assertEqual(row["subprojects"][0]["open_tasks"], 1)

    def test_duplicate_names_are_refused(self):
        self.assertEqual(self.post("projects/", {"name": "amstack"}).status_code, 400)
        response = self.post("subprojects/", {"project": self.project.pk, "name": "dashboard"})
        self.assertEqual(response.status_code, 400)
        other = Project.objects.create(name="Jovira")
        self.assertEqual(self.post("subprojects/", {"project": other.pk, "name": "Dashboard"}).status_code, 201)

    def test_bad_color_is_refused(self):
        self.assertEqual(self.post("projects/", {"name": "X", "color": "red"}).status_code, 400)

    def test_project_or_sub_with_tasks_is_archived_not_deleted(self):
        self.assertEqual(self.client.delete(f"{BASE}projects/{self.project.pk}/").status_code, 409)
        self.assertEqual(self.client.delete(f"{BASE}subprojects/{self.sub.pk}/").status_code, 409)
        self.assertEqual(self.patch(f"projects/{self.project.pk}/", {"is_archived": True}).status_code, 200)
        self.project.refresh_from_db()
        self.assertTrue(self.project.is_archived)

    def test_empty_project_can_be_deleted(self):
        empty = Project.objects.create(name="Empty")
        SubProject.objects.create(project=empty, name="Part")
        self.assertEqual(self.client.delete(f"{BASE}projects/{empty.pk}/").status_code, 204)
        self.assertFalse(Project.objects.filter(pk=empty.pk).exists())

    def test_subproject_cannot_move_project(self):
        other = Project.objects.create(name="Jovira")
        self.patch(f"subprojects/{self.sub.pk}/", {"project": other.pk, "name": "Renamed"})
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.project, self.project)
        self.assertEqual(self.sub.name, "Renamed")


class TaskTests(PlannerTestCase):
    def test_create_with_istanbul_time(self):
        response = self.post(
            "tasks/",
            {"title": " Late call ", "project": self.project.pk, "date": "2026-03-10", "start_time": "23:30"},
        )
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        self.assertEqual(data["title"], "Late call")
        self.assertEqual(data["date"], "2026-03-10")
        self.assertEqual(data["start_time"], "23:30")
        task = Task.objects.get(pk=data["id"])
        # 23:30 in Istanbul (UTC+3) is 20:30 UTC on the same day.
        self.assertEqual(task.starts_at, utc(2026, 3, 10, 20, 30))

    def test_early_morning_istanbul_is_previous_day_in_utc(self):
        data = self.post(
            "tasks/", {"title": "Early", "project": self.project.pk, "date": "2026-03-10", "start_time": "01:00"}
        ).json()
        self.assertEqual(Task.objects.get(pk=data["id"]).starts_at, utc(2026, 3, 9, 22, 0))
        self.assertEqual(data["date"], "2026-03-10")

    def test_start_time_needs_date(self):
        response = self.post("tasks/", {"title": "X", "project": self.project.pk, "start_time": "10:00"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("start_time", response.json())

    def test_all_day_task_has_no_start(self):
        data = self.post("tasks/", {"title": "X", "project": self.project.pk, "date": "2026-03-10"}).json()
        self.assertIsNone(data["start_time"])
        self.assertIsNone(Task.objects.get(pk=data["id"]).starts_at)

    def test_moving_date_keeps_the_time(self):
        self.patch(f"tasks/{self.task.pk}/", {"date": "2026-03-10", "start_time": "09:15"})
        data = self.patch(f"tasks/{self.task.pk}/", {"date": "2026-03-12"}).json()
        self.assertEqual((data["date"], data["start_time"]), ("2026-03-12", "09:15"))
        data = self.patch(f"tasks/{self.task.pk}/", {"date": None, "start_time": None}).json()
        self.assertEqual((data["date"], data["start_time"]), (None, None))

    def test_subproject_must_belong_to_project(self):
        other = Project.objects.create(name="Jovira")
        response = self.post("tasks/", {"title": "X", "project": other.pk, "subproject": self.sub.pk})
        self.assertEqual(response.status_code, 400)
        self.assertIn("subproject", response.json())

    def test_changing_project_drops_old_subproject(self):
        other = Project.objects.create(name="Jovira")
        data = self.patch(f"tasks/{self.task.pk}/", {"project": other.pk}).json()
        self.assertEqual(data["project"], other.pk)
        self.assertIsNone(data["subproject"])

    def test_archived_project_cannot_get_new_tasks(self):
        self.project.is_archived = True
        self.project.save()
        self.assertEqual(self.post("tasks/", {"title": "X", "project": self.project.pk}).status_code, 400)
        # Existing tasks of an archived project can still be edited.
        self.assertEqual(self.patch(f"tasks/{self.task.pk}/", {"title": "Renamed"}).status_code, 200)

    def test_estimate_limits(self):
        for value, code in ((4, 400), (5, 201), (1440, 201), (1441, 400)):
            response = self.post("tasks/", {"title": "X", "project": self.project.pk, "estimate_minutes": value})
            self.assertEqual(response.status_code, code, value)

    def test_filters(self):
        Task.objects.create(title="March 31", project=self.project, date=date(2026, 3, 31), assignee="Mona")
        Task.objects.create(title="April 1", project=self.project, date=date(2026, 4, 1), is_done=True)
        titles = lambda q: [t["title"] for t in self.client.get(BASE + "tasks/" + q).json()]  # noqa: E731
        self.assertEqual(titles("?from=2026-03-01&to=2026-03-31"), ["March 31"])
        self.assertEqual(titles("?from=2026-04-01&to=2026-04-30"), ["April 1"])
        self.assertEqual(titles("?undated=1"), ["Build planner"])
        self.assertEqual(titles("?assignee=mona"), ["March 31"])
        self.assertEqual(titles("?done=1"), ["April 1"])
        self.assertEqual(titles("?q=april"), ["April 1"])
        self.assertEqual(self.client.get(BASE + "tasks/?from=31-03-2026").status_code, 400)

    @override_settings(PLANNER_TIME_ZONE="Europe/Istanbul")
    def test_completed_date_filter_uses_istanbul_days(self):
        def done(title, at):
            return Task.objects.create(title=title, project=self.project, is_done=True, done_at=at)

        done("Late on March 10", utc(2026, 3, 10, 20, 59))  # 23:59 Istanbul, March 10
        done("Just after midnight", utc(2026, 3, 10, 21, 0))  # 00:00 Istanbul, March 11
        done("March 12", utc(2026, 3, 12, 9))
        # A done task with no completion time only shows up without a date filter.
        Task.objects.create(title="Done, no time", project=self.project, is_done=True)
        # Open tasks never match a completion filter.
        Task.objects.create(title="Open", project=self.project, done_at=None)

        def titles(q):
            return sorted(t["title"] for t in self.client.get(BASE + "tasks/" + q).json())

        self.assertEqual(titles("?done_from=2026-03-11&done_to=2026-03-11"), ["Just after midnight"])
        self.assertEqual(titles("?done_from=2026-03-11"), ["Just after midnight", "March 12"])
        self.assertEqual(titles("?done_to=2026-03-10"), ["Late on March 10"])
        self.assertEqual(
            titles(f"?done_from=2026-03-01&project={self.project.pk}"),
            ["Just after midnight", "Late on March 10", "March 12"],
        )
        self.assertEqual(self.client.get(BASE + "tasks/?done_from=11-03-2026").status_code, 400)

    def test_reopening_clears_the_completion_time(self):
        self.patch(f"tasks/{self.task.pk}/", {"is_done": True})
        self.task.refresh_from_db()
        self.assertIsNotNone(self.task.done_at)
        response = self.patch(f"tasks/{self.task.pk}/", {"is_done": False})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_done"])
        self.assertIsNone(response.json()["done_at"])

    def test_archived_project_and_its_tasks_can_be_read(self):
        self.project.is_archived = True
        self.project.save()
        response = self.client.get(BASE + f"projects/{self.project.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["is_archived"])
        tasks = self.client.get(BASE + f"tasks/?project={self.project.pk}").json()
        self.assertEqual([t["title"] for t in tasks], ["Build planner"])

    def test_assignee_suggestions(self):
        Task.objects.create(title="a", project=self.project, assignee="Mona")
        Task.objects.create(title="b", project=self.project, assignee="mona")
        Task.objects.create(title="d", project=self.project, assignee="Mona")
        Task.objects.create(title="c", project=self.project, assignee="Ali")
        self.assertEqual(self.client.get(BASE + "assignees/").json(), ["Ali", "Mona"])

    def test_task_with_tracked_time_cannot_be_deleted(self):
        TimeEntry.objects.create(task=self.task, started_at=utc(2026, 1, 1, 8), ended_at=utc(2026, 1, 1, 9))
        self.assertEqual(self.client.delete(f"{BASE}tasks/{self.task.pk}/").status_code, 409)
        TimeEntry.objects.all().delete()
        self.assertEqual(self.client.delete(f"{BASE}tasks/{self.task.pk}/").status_code, 204)


class TimerTests(PlannerTestCase):
    def setUp(self):
        super().setUp()
        self.other = Task.objects.create(title="Other", project=self.project)

    def test_start_switches_the_running_timer(self):
        data = self.post("timer/start/", {"task": self.task.pk}).json()
        self.assertEqual(data["running"]["task"]["id"], self.task.pk)
        self.assertTrue(data["running"]["task"]["is_running"])
        first = TimeEntry.objects.get()
        TimeEntry.objects.filter(pk=first.pk).update(started_at=timezone.now() - timedelta(minutes=5))
        data = self.post("timer/start/", {"task": self.other.pk}).json()
        self.assertEqual(data["running"]["task"]["id"], self.other.pk)
        self.assertEqual(TimeEntry.objects.filter(ended_at__isnull=True).count(), 1)
        first.refresh_from_db()
        self.assertIsNotNone(first.ended_at)

    def test_starting_the_same_task_twice_keeps_one_entry(self):
        self.post("timer/start/", {"task": self.task.pk})
        self.post("timer/start/", {"task": self.task.pk})
        self.assertEqual(TimeEntry.objects.count(), 1)

    def test_stop(self):
        self.post("timer/start/", {"task": self.task.pk})
        TimeEntry.objects.update(started_at=timezone.now() - timedelta(minutes=10))
        data = self.post("timer/stop/").json()
        self.assertIsNone(data["running"])
        self.assertGreaterEqual(data["today_seconds"], 0)
        self.assertFalse(TimeEntry.objects.filter(ended_at__isnull=True).exists())
        # Stopping with nothing running is fine.
        self.assertEqual(self.post("timer/stop/").status_code, 200)

    def test_completing_a_task_stops_its_timer(self):
        self.post("timer/start/", {"task": self.task.pk})
        TimeEntry.objects.update(started_at=timezone.now() - timedelta(minutes=10))
        data = self.patch(f"tasks/{self.task.pk}/", {"is_done": True}).json()
        self.assertTrue(data["is_done"])
        self.assertIsNotNone(data["done_at"])
        self.assertFalse(data["is_running"])
        self.assertGreaterEqual(data["tracked_seconds"], 600)
        self.assertFalse(TimeEntry.objects.filter(ended_at__isnull=True).exists())

    def test_completing_another_task_leaves_the_timer(self):
        self.post("timer/start/", {"task": self.task.pk})
        self.patch(f"tasks/{self.other.pk}/", {"is_done": True})
        self.assertTrue(TimeEntry.objects.filter(task=self.task, ended_at__isnull=True).exists())

    def test_starting_a_done_task_reopens_it(self):
        self.task.is_done = True
        self.task.done_at = timezone.now()
        self.task.save()
        self.post("timer/start/", {"task": self.task.pk})
        self.task.refresh_from_db()
        self.assertFalse(self.task.is_done)
        self.assertIsNone(self.task.done_at)

    def test_database_allows_only_one_running_timer(self):
        TimeEntry.objects.create(task=self.task, started_at=timezone.now())
        with self.assertRaises(IntegrityError), transaction.atomic():
            TimeEntry.objects.create(task=self.other, started_at=timezone.now())

    def test_concurrent_start_returns_conflict(self):
        with mock.patch.object(services, "start_timer", side_effect=IntegrityError):
            self.assertEqual(self.post("timer/start/", {"task": self.task.pk}).status_code, 409)

    def test_bad_task(self):
        self.assertEqual(self.post("timer/start/", {}).status_code, 400)
        self.assertEqual(self.post("timer/start/", {"task": 99999}).status_code, 404)

    def test_entry_must_end_after_start(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            TimeEntry.objects.create(task=self.task, started_at=utc(2026, 1, 1, 9), ended_at=utc(2026, 1, 1, 9))


class TimeEntryTests(PlannerTestCase):
    def setUp(self):
        super().setUp()
        self.entry = TimeEntry.objects.create(
            task=self.task, started_at=utc(2026, 1, 1, 8), ended_at=utc(2026, 1, 1, 9)
        )

    def test_list_by_task(self):
        rows = self.client.get(f"{BASE}time-entries/?task={self.task.pk}").json()
        self.assertEqual([(r["id"], r["seconds"]) for r in rows], [(self.entry.pk, 3600)])

    def test_edit(self):
        response = self.patch(f"time-entries/{self.entry.pk}/", {"ended_at": "2026-01-01T08:30:00Z"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["seconds"], 1800)

    def test_edit_validation(self):
        url = f"time-entries/{self.entry.pk}/"
        self.assertEqual(self.patch(url, {"ended_at": "2026-01-01T07:00:00Z"}).status_code, 400)
        self.assertEqual(self.patch(url, {"ended_at": None}).status_code, 400)
        future = (timezone.now() + timedelta(hours=1)).isoformat()
        self.assertEqual(self.patch(url, {"ended_at": future}).status_code, 400)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.ended_at, utc(2026, 1, 1, 9))

    def test_delete(self):
        self.assertEqual(self.client.delete(f"{BASE}time-entries/{self.entry.pk}/").status_code, 204)
        self.assertFalse(TimeEntry.objects.exists())

    def test_no_create(self):
        response = self.post("time-entries/", {"task": self.task.pk, "started_at": "2026-01-01T08:00:00Z"})
        self.assertEqual(response.status_code, 405)


@override_settings(PLANNER_TIME_ZONE="Europe/Istanbul")
class TimezoneTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P")
        self.task = Task.objects.create(title="T", project=self.project)

    def test_local_today_flips_at_istanbul_midnight(self):
        self.assertEqual(local_today(utc(2026, 3, 10, 20, 59)), date(2026, 3, 10))
        self.assertEqual(local_today(utc(2026, 3, 10, 21, 0)), date(2026, 3, 11))

    def test_day_bounds(self):
        self.assertEqual(day_bounds(date(2026, 3, 11)), (utc(2026, 3, 10, 21), utc(2026, 3, 11, 21)))
        self.assertEqual(local_to_utc(date(2026, 12, 31), time(23, 59)), utc(2026, 12, 31, 20, 59))

    def test_today_total_splits_entries_at_midnight(self):
        # 23:00 to 01:00 Istanbul time, across the night of March 10 to 11.
        TimeEntry.objects.create(task=self.task, started_at=utc(2026, 3, 10, 20), ended_at=utc(2026, 3, 10, 22))
        now = utc(2026, 3, 11, 9)
        self.assertEqual(services.seconds_on_day(date(2026, 3, 10), now), 3600)
        self.assertEqual(services.seconds_on_day(date(2026, 3, 11), now), 3600)
        self.assertEqual(services.seconds_on_day(date(2026, 3, 12), now), 0)

    def test_running_entry_counts_until_now(self):
        TimeEntry.objects.create(task=self.task, started_at=utc(2026, 3, 11, 6))
        self.assertEqual(services.seconds_on_day(date(2026, 3, 11), utc(2026, 3, 11, 6, 30)), 1800)
