"""Serializers for the calendar app."""

from rest_framework import serializers

from .models import Meeting


class MeetingSerializer(serializers.ModelSerializer):
    team_name = serializers.SerializerMethodField()
    category_title = serializers.SerializerMethodField()
    category_slug = serializers.SerializerMethodField()
    # Whether the caller may open the meeting's collection. The frontend uses
    # this to decide if a "Open COUNCIL" action would lead anywhere: a
    # committee folder is private, and a meeting in it is still visible as a
    # date, but the documents behind it are not.
    can_open_folder = serializers.SerializerMethodField()
    # `files` replaced the single `file` ForeignKey, but the browser only ever
    # needed one link per meeting. `file` / `file_title` are therefore kept as
    # derived fields pointing at the first *visible* attachment, so no
    # frontend change was required. `attachments` exposes the full list.
    attachments = serializers.SerializerMethodField()
    file = serializers.SerializerMethodField()
    file_title = serializers.SerializerMethodField()
    is_mine = serializers.SerializerMethodField()
    attendee_names = serializers.SerializerMethodField()
    group_names = serializers.SerializerMethodField()

    class Meta:
        model = Meeting
        fields = (
            'id', 'title', 'description', 'location', 'starts_at', 'ends_at',
            'team', 'team_name', 'category', 'category_title', 'category_slug',
            'can_open_folder', 'attachments', 'file', 'file_title',
            'attendees', 'attendee_names', 'groups', 'group_names', 'is_mine',
            'created_at',
        )
        read_only_fields = ('created_at',)

    def _user(self):
        request = self.context.get('request')
        return getattr(request, 'user', None) if request else None

    def _visible_files(self, obj):
        """Attachments this caller may open.

        Meeting visibility and document visibility are different questions: a
        meeting can be listed so people know it happened without its agenda
        being readable. Serialsing the titles regardless would both leak their
        existence and produce a link that 404s.
        """
        user = self._user()
        files = obj.files.order_by('id')
        if not user or not user.is_authenticated:
            return []
        return [stored for stored in files if stored.can_view(user)]

    def get_team_name(self, obj):
        return obj.team.name if obj.team else 'All teams'

    def get_category_title(self, obj):
        return obj.category.title if obj.category else None

    def get_category_slug(self, obj):
        return obj.category.slug if obj.category else None

    def get_can_open_folder(self, obj):
        user = self._user()
        if not user or not user.is_authenticated:
            return False
        return bool(obj.category and obj.category.can_view(user))

    def get_attachments(self, obj):
        return [
            {'id': stored.id, 'title': stored.title}
            for stored in self._visible_files(obj)
        ]

    def get_file(self, obj):
        visible = self._visible_files(obj)
        return visible[0].id if visible else None

    def get_file_title(self, obj):
        visible = self._visible_files(obj)
        return visible[0].title if visible else None

    def get_is_mine(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        return obj.is_mine(user) if user and user.is_authenticated else False

    def get_attendee_names(self, obj):
        return [user.username for user in obj.attendees.all()]

    def get_group_names(self, obj):
        return [group.name for group in obj.groups.all()]

    def validate(self, attrs):
        starts_at = attrs.get('starts_at')
        ends_at = attrs.get('ends_at')
        if self.instance is not None:
            starts_at = starts_at or self.instance.starts_at
            if 'ends_at' not in attrs:
                ends_at = self.instance.ends_at
        if starts_at and ends_at and ends_at <= starts_at:
            raise serializers.ValidationError({
                'ends_at': 'The end time must be after the start time.',
            })
        return attrs
