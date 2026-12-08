"""Archive meetings whose 24-hour staging window closed before this feature.

Usage:
    manage.py backfill_meeting_archives --dry-run
    manage.py backfill_meeting_archives

Walks past meetings that have no sealed archive, moves their staged documents
into a per-meeting folder with the meeting's ACL copied, and seals it.
Idempotent: re-running skips meetings that are already sealed.
"""

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from calendar_app.archive import ARCHIVE_DELAY, archive_meeting
from calendar_app.models import Meeting


class Command(BaseCommand):
    help = 'Create sealed archive folders for meetings that are already due.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Report what would happen without writing anything.',
        )

    def handle(self, *args, **options):
        cutoff = timezone.now() - ARCHIVE_DELAY
        pending = Meeting.objects.filter(
            Q(ends_at__lt=cutoff) |
            Q(ends_at__isnull=True, starts_at__lt=cutoff),
        ).filter(
            Q(archive_category__isnull=True) |
            Q(archive_category__archived_at__isnull=True),
        ).order_by('starts_at')

        if not pending.exists():
            self.stdout.write('Nothing to backfill: every due meeting is archived.')
            return

        for meeting in pending:
            files = list(meeting.files.all())
            if options['dry_run']:
                self.stdout.write(
                    f'[dry-run] {meeting.title} ({meeting.starts_at:%Y-%m-%d}): '
                    f'would create archive and link {len(files)} file(s).',
                )
                continue

            folder = archive_meeting(meeting)
            self.stdout.write(
                f'{meeting.title} ({meeting.starts_at:%Y-%m-%d}): archive '
                f'{folder.slug}, {len(files)} file(s) linked — sealed.',
            )
        self.stdout.write(self.style.SUCCESS('Backfill complete.'))
