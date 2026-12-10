"""Serializers for the calendar app."""

from rest_framework import serializers

from documents.serializers import StoredFileSerializer

from .models import Meeting


class MeetingSerializer(serializers.ModelSerializer):
    team_name = serializers.SerializerMethodField()
    category_title = serializers.SerializerMethodField()
    category_slug = serializers.SerializerMethodField()
    # The Resources folder holding the meeting's documents. A shared
    # attachment folder takes precedence over the committee-root fallback.
    folder_title = serializers.SerializerMethodField()
    folder_slug = serializers.SerializerMethodField()
    # Whether the caller may open that folder. The frontend uses this to
    # decide if an "Open COUNCIL" action would lead anywhere: a committee
    # folder is private, and a meeting in it is still visible as a date, but
    # the documents behind it are not.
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
    # Writable file ids: staff attach staged agendas/annexures to the
    # meeting from the portal, without leaving for Django admin. Each id is
    # checked with StoredFile.can_view — attaching a file the caller cannot
    # open is rejected, so one meeting cannot smuggle another's records.
    file_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, write_only=True,
    )
    # Sealed archive folder: ordinary members see these only once the
    # meeting ends. The frontend renders an "Archive · N files" link from
    # them, separate from the existing related-resource link.
    archive_slug = serializers.SerializerMethodField()
    archived_at = serializers.SerializerMethodField()
    archive_file_count = serializers.SerializerMethodField()

    class Meta:
        model = Meeting
        fields = (
            'id', 'title', 'description', 'location', 'starts_at', 'ends_at',
            'team', 'team_name', 'category', 'category_title', 'category_slug',
            'folder_title', 'folder_slug', 'can_open_folder',
            'attachments', 'file', 'file_title',
            'attendees', 'attendee_names', 'groups', 'group_names', 'is_mine',
            'archive_slug', 'archived_at', 'archive_file_count',
            'file_ids', 'created_at',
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

        Files staged in the meeting's own archive folder resolve against the
        meeting's audience, not the folder's seal: an unsealed pre-meeting
        folder hides from browsing, but the meeting explicitly attached these
        files to this audience. Once sealed, the ordinary folder ACL applies.
        """
        user = self._user()
        files = obj.files.order_by('id')
        if not user or not user.is_authenticated:
            return []
        archive_id = getattr(obj, 'archive_category_id', None)
        visible = []
        for stored in files:
            if (archive_id and stored.category_id == archive_id
                    and not stored.category.is_sealed
                    and obj.is_visible_to(user)):
                visible.append(stored)
            elif stored.can_view(user):
                visible.append(stored)
        return visible

    def get_team_name(self, obj):
        return obj.team.name if obj.team else 'All teams'

    def get_category_title(self, obj):
        return obj.category.title if obj.category else None

    def get_category_slug(self, obj):
        return obj.category.slug if obj.category else None

    def _meeting_folder(self, obj):
        """The Resources folder a meeting's documents belong to."""
        cache = getattr(self, '_meeting_folders', None)
        if cache is None:
            cache = self._meeting_folders = {}
        if obj.pk not in cache:
            folder = obj.category
            if folder is None:
                files = obj.files.select_related('category').order_by('id')
                category_ids = set(
                    files.values_list('category_id', flat=True),
                )
                if len(category_ids) == 1:
                    category_id = next(iter(category_ids))
                    if category_id is not None:
                        first_file = files.first()
                        if first_file is not None:
                            folder = first_file.category
            if folder is None:
                from .archive import staging_folder

                folder = staging_folder(obj)
            cache[obj.pk] = folder
        return cache[obj.pk]

    def _visible_meeting_folder(self, obj):
        user = self._user()
        folder = self._meeting_folder(obj)
        if (folder is None or not user or not user.is_authenticated
                or not folder.can_view(user)):
            return None
        return folder

    def get_folder_title(self, obj):
        folder = self._visible_meeting_folder(obj)
        return folder.title if folder else None

    def get_folder_slug(self, obj):
        folder = self._visible_meeting_folder(obj)
        return folder.slug if folder else None

    def get_can_open_folder(self, obj):
        return self._visible_meeting_folder(obj) is not None

    def get_attachments(self, obj):
        # Full file payloads so the meeting page can render the same file
        # cards as the Resources folder. Only files the caller may open are
        # included, so this never widens access.
        return StoredFileSerializer(
            self._visible_files(obj), many=True, context=self.context,
        ).data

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

    def _archive_folder(self, obj):
        """The sealed folder, or None when the caller may not know it."""
        folder = getattr(obj, 'archive_category', None)
        if folder is None:
            return None
        user = self._user()
        if not user or not user.is_authenticated:
            return None
        # Unsealed pre-meeting folders stay hidden from ordinary members;
        # staff and archive holders stage the agenda inside them.
        if not folder.is_sealed and not (
                user.is_staff or user.is_superuser or
                user.has_perm('calendar_app.archive_meetings')):
            return None
        if not folder.can_view(user):
            return None
        return folder

    def get_archive_slug(self, obj):
        folder = self._archive_folder(obj)
        return folder.slug if folder else None

    def get_archived_at(self, obj):
        folder = self._archive_folder(obj)
        return folder.archived_at if folder else None

    def get_archive_file_count(self, obj):
        folder = self._archive_folder(obj)
        if folder is None:
            return 0
        user = self._user()
        return sum(1 for stored in folder.files.filter(is_published=True)
                   if stored.can_view(user))

    def validate(self, attrs):
        starts_at = attrs.get('starts_at', getattr(
            self.instance, 'starts_at', None))
        ends_at = attrs.get('ends_at', getattr(
            self.instance, 'ends_at', None))
        if starts_at and ends_at and ends_at <= starts_at:
            raise serializers.ValidationError({
                'ends_at': 'The end time must be after the start time.',
            })
        file_ids = attrs.get('file_ids')
        if file_ids is not None:
            from documents.models import StoredFile

            user = self._user()
            seen = []
            for raw in file_ids:
                if raw in seen:
                    continue
                seen.append(raw)
                try:
                    stored = StoredFile.objects.get(pk=raw)
                except StoredFile.DoesNotExist:
                    raise serializers.ValidationError({
                        'file_ids': f'File {raw} does not exist.',
                    })
                if not user or not stored.can_view(user):
                    raise serializers.ValidationError({
                        'file_ids': f'File {raw} was not found.',
                    })
            attrs['file_ids'] = seen
        return attrs

    def _apply_file_ids(self, meeting, file_ids):
        if file_ids is None:
            return
        meeting.files.set(file_ids)

    def create(self, validated_data):
        file_ids = validated_data.pop('file_ids', None)
        meeting = super().create(validated_data)
        self._apply_file_ids(meeting, file_ids)
        return meeting

    def update(self, instance, validated_data):
        file_ids = validated_data.pop('file_ids', None)
        meeting = super().update(instance, validated_data)
        self._apply_file_ids(meeting, file_ids)
        return meeting
