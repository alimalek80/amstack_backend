from django.utils import timezone
from rest_framework import serializers

from .models import Project, SubProject, Task, TimeEntry
from .timeutils import local_to_utc


def _seconds(value) -> int:
    return int(value.total_seconds()) if value else 0


class SubProjectSerializer(serializers.ModelSerializer):
    tracked_seconds = serializers.SerializerMethodField()
    open_tasks = serializers.SerializerMethodField()

    class Meta:
        model = SubProject
        fields = ["id", "project", "name", "is_archived", "order", "tracked_seconds", "open_tasks"]

    def get_tracked_seconds(self, obj):
        return self.context.get("tracked_sub", {}).get(obj.pk, 0)

    def get_open_tasks(self, obj):
        return self.context.get("open_sub", {}).get(obj.pk, 0)

    def get_fields(self):
        fields = super().get_fields()
        # A sub-project cannot move to another project.
        if self.instance is not None and not isinstance(self.instance, list):
            fields["project"].read_only = True
        return fields

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Enter a name.")
        return value

    def validate(self, attrs):
        project = attrs.get("project") or (self.instance and self.instance.project)
        name = attrs.get("name")
        if project and name:
            clash = SubProject.objects.filter(project=project, name__iexact=name)
            if self.instance:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise serializers.ValidationError({"name": "This project already has a sub-project with this name."})
        return attrs


class ProjectSerializer(serializers.ModelSerializer):
    subprojects = serializers.SerializerMethodField()
    tracked_seconds = serializers.SerializerMethodField()
    open_tasks = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = ["id", "name", "color", "is_archived", "order", "subprojects", "tracked_seconds", "open_tasks"]

    def get_subprojects(self, obj):
        return SubProjectSerializer(obj.subprojects.all(), many=True, context=self.context).data

    def get_tracked_seconds(self, obj):
        return self.context.get("tracked_project", {}).get(obj.pk, 0)

    def get_open_tasks(self, obj):
        return self.context.get("open_project", {}).get(obj.pk, 0)

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Enter a name.")
        clash = Project.objects.filter(name__iexact=value)
        if self.instance:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError("A project with this name already exists.")
        return value

    def validate_color(self, value):
        return value.lower()


class TaskSerializer(serializers.ModelSerializer):
    start_time = serializers.TimeField(
        format="%H:%M", input_formats=["%H:%M", "%H:%M:%S"], allow_null=True, required=False
    )
    tracked_seconds = serializers.SerializerMethodField()
    is_running = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = [
            "id",
            "title",
            "project",
            "subproject",
            "assignee",
            "date",
            "start_time",
            "estimate_minutes",
            "notes",
            "is_done",
            "done_at",
            "tracked_seconds",
            "is_running",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["done_at", "created_at", "updated_at"]

    def get_tracked_seconds(self, obj):
        if hasattr(obj, "tracked"):
            return _seconds(obj.tracked)
        now = timezone.now()
        return sum(_seconds((e.ended_at or now) - e.started_at) for e in obj.time_entries.all())

    def get_is_running(self, obj):
        return self.context.get("running_task_id") == obj.pk

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Enter a title.")
        return value

    def validate_assignee(self, value):
        return value.strip()

    def validate(self, attrs):
        instance = self.instance
        project = attrs.get("project", instance.project if instance else None)
        subproject = attrs.get("subproject", instance.subproject if instance else None)
        day = attrs.get("date", instance.date if instance else None)
        if "start_time" in attrs:
            start = attrs["start_time"]
        else:
            start = instance.start_time if instance else None

        project_changed = "project" in attrs and (instance is None or attrs["project"] != instance.project)
        if project_changed and project.is_archived:
            raise serializers.ValidationError({"project": "This project is archived."})
        if "project" in attrs and "subproject" not in attrs and instance and project_changed:
            # Moving to another project drops a sub-project from the old one.
            subproject = None
            attrs["subproject"] = None
        if subproject is not None:
            if subproject.project_id != project.pk:
                raise serializers.ValidationError({"subproject": "This sub-project belongs to another project."})
            sub_changed = "subproject" in attrs and (instance is None or attrs["subproject"] != instance.subproject)
            if sub_changed and subproject.is_archived:
                raise serializers.ValidationError({"subproject": "This sub-project is archived."})
        if start is not None and day is None:
            raise serializers.ValidationError({"start_time": "Pick a date for a task with a start time."})

        attrs.pop("start_time", None)
        attrs["starts_at"] = local_to_utc(day, start) if (day and start is not None) else None
        if "is_done" in attrs and (instance is None or attrs["is_done"] != instance.is_done):
            attrs["done_at"] = timezone.now() if attrs["is_done"] else None
        return attrs


class TimeEntrySerializer(serializers.ModelSerializer):
    seconds = serializers.SerializerMethodField()

    class Meta:
        model = TimeEntry
        fields = ["id", "task", "started_at", "ended_at", "seconds"]
        read_only_fields = ["task"]

    def get_seconds(self, obj):
        return _seconds((obj.ended_at or timezone.now()) - obj.started_at)

    def validate(self, attrs):
        instance = self.instance
        started = attrs.get("started_at", instance.started_at)
        ended = attrs.get("ended_at", instance.ended_at)
        now = timezone.now()
        if instance.ended_at is not None and ended is None:
            raise serializers.ValidationError({"ended_at": "Enter an end time."})
        if started > now:
            raise serializers.ValidationError({"started_at": "The start cannot be in the future."})
        if ended is not None:
            if ended > now:
                raise serializers.ValidationError({"ended_at": "The end cannot be in the future."})
            if ended <= started:
                raise serializers.ValidationError({"ended_at": "The end must be after the start."})
        return attrs
