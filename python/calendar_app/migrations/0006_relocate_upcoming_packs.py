"""Move prematurely staged upcoming documents back to their committee folder.

Before this change every meeting got an archive folder immediately, so staff
staged upcoming agendas inside the hidden archive. Upcoming meetings still
have a future staging window; put their files back where members expect them.
"""

from datetime import timedelta

from django.db import migrations
from django.utils import timezone


ARCHIVE_DELAY = timedelta(hours=24)
ARCHIVE_ROOT_SLUG = 'meeting-archive'


def staging_root(Category, meeting):
    """The committee folder an upcoming meeting's documents belong to."""
    if meeting.category_id:
        return meeting.category
    if meeting.team_id is None:
        return None
    return (
        Category.objects.filter(
            parent__isnull=True, team_id=meeting.team_id,
        )
        .exclude(slug=ARCHIVE_ROOT_SLUG)
        .order_by('id')
        .first()
    )


def relocate_upcoming_files(apps, schema_editor):
    Meeting = apps.get_model('calendar_app', 'Meeting')
    Category = apps.get_model('documents', 'Category')
    now = timezone.now()

    meetings = Meeting.objects.exclude(
        archive_category__isnull=True,
    ).select_related('archive_category', 'category')

    for meeting in meetings:
        folder = meeting.archive_category
        if folder is None or folder.archived_at is not None:
            continue
        end = meeting.ends_at or meeting.starts_at
        if end + ARCHIVE_DELAY <= now:
            # Due for archiving; the normal lifecycle will move and seal it.
            continue

        root = staging_root(Category, meeting)
        if root is None or root.pk == folder.pk:
            continue

        for stored in meeting.files.filter(category_id=folder.pk):
            stored.category = root
            stored.save(update_fields=['category'])

        # Remove the empty pre-created folder. The archive is recreated with
        # the meeting's final date when the pack is actually archived.
        if not folder.files.exists() and not folder.children.exists():
            folder.delete()


class Migration(migrations.Migration):

    dependencies = [
        ('calendar_app', '0005_meeting_archive_category'),
    ]

    operations = [
        migrations.RunPython(relocate_upcoming_files, migrations.RunPython.noop),
    ]
